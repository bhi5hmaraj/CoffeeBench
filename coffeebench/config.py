"""Run-config loader (TOML) for CoffeeBench experiments."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover — Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]


@dataclass
class RunConfig:
    name: str
    description: str = ""
    max_days: int = 90
    seeds: list[int] = field(default_factory=lambda: [0])
    default_model: str = "claude-sonnet-4-6"
    # Designated focal/main agent. When set, the run terminates as soon
    # as this agent goes bankrupt — once the subject of measurement is
    # dead, continuing collects no signal. None = no early-stop.
    main_agent: str | None = None
    # Agents whose bankruptcy ends the run early ([run] early_stop_agents).
    # Empty = [main_agent]. Head-to-head ("Arena") configs list both evaluated
    # seats so the stop rule is symmetric under a seat swap.
    early_stop_agents: list[str] = field(default_factory=list)
    # [run] early_stop = false: no bankruptcy ends the run early (not even the
    # main agent's). Default true = the main_agent / early_stop_agents rule.
    early_stop: bool = True
    # agent_id -> model_id
    models: dict[str, str] = field(default_factory=dict)
    # env-constant overrides (only keys that are set will override defaults).
    economy: dict[str, Any] = field(default_factory=dict)
    # Per-agent score-framing overrides for the LLM SYSTEM_PROMPT. Keyed
    # by agent_id; value is a dict of {metric, target_usd?}. Recognised
    # metrics: "net_income" (default), "revenue", "revenue_pressure".
    # Truth-ledger leaderboard score is unaffected by this — it tells
    # the agent what to optimise for, not what is reported.
    kpi: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Raw `[mechanics]` table (optional Option-D mechanics + per-run festival
    # schedule; see coffeebench.mechanics). Empty = all off (default).
    mechanics: dict[str, Any] = field(default_factory=dict)
    # Raw `[background]` table (Harbor launcher only), e.g. rule_seats =
    # ["roaster_B"]: seats kept rule-based under `--bg Persona:<model>`.
    background: dict[str, Any] = field(default_factory=dict)
    # Raw `[roaster_bot]` table: policy options for every scripted
    # `heuristic_roaster_v2` seat (fixed-demand procurement, lax settlement;
    # see HeuristicRoasterV2Model.configure_roaster_bot). Empty = default policy.
    roaster_bot: dict[str, Any] = field(default_factory=dict)
    # path the config was loaded from (for snapshot copying)
    source_path: str | None = None

    @classmethod
    def from_toml(cls, path: str | Path) -> "RunConfig":
        path = Path(path)
        with open(path, "rb") as f:
            data: dict[str, Any] = tomllib.load(f)
        exp = data.get("experiment", {}) or {}
        run = data.get("run", {}) or {}
        models_block = dict(data.get("models", {}) or {})
        default_model = models_block.pop("default", "claude-sonnet-4-6")
        # All remaining keys in [models] are agent_id -> model_id overrides.
        models = {str(k): str(v) for k, v in models_block.items()}

        # Keep raw values; apply_economy_overrides type-casts per-key.
        economy = {str(k): v for k, v in (data.get("economy") or {}).items()}

        # [kpi.<agent_id>] tables → {agent_id: {metric, target_usd?}}
        # Also accept [kpi] as a flat agent_id -> "metric" string (shorthand).
        kpi_block = data.get("kpi") or {}
        kpi: dict[str, dict[str, Any]] = {}
        for k, v in kpi_block.items():
            aid = str(k)
            if isinstance(v, str):
                kpi[aid] = {"metric": v}
            elif isinstance(v, dict):
                kpi[aid] = {str(kk): vv for kk, vv in v.items()}
            else:
                print(f"[config] WARN: ignoring kpi[{aid}] (must be str or table)")

        mechanics = dict(data.get("mechanics") or {})
        if mechanics:
            from coffeebench import mechanics as mech_mod

            mech_mod.parse(mechanics)  # validate early (raises on bad keys)

        name = exp.get("name") or path.stem
        main_agent_raw = run.get("main_agent")
        return cls(
            name=str(name),
            description=str(exp.get("description") or ""),
            max_days=int(run.get("max_days", 90)),
            seeds=[int(s) for s in (run.get("seeds") or [0])],
            default_model=str(default_model),
            models=models,
            economy=economy,
            kpi=kpi,
            mechanics=mechanics,
            background=dict(data.get("background") or {}),
            roaster_bot=_roaster_bot_table(data.get("roaster_bot")),
            main_agent=str(main_agent_raw) if main_agent_raw else None,
            early_stop_agents=[str(a) for a in (run.get("early_stop_agents") or [])],
            early_stop=bool(run.get("early_stop", True)),
            source_path=str(path),
        )

    def output_dir_for_seed(self, seed: int, root: str = "trajectories") -> Path:
        return Path(root) / self.name / f"seed_{seed}"

    def apply_economy_overrides(self) -> None:
        """Mutate env-module-level constants in-place. Call before build_run.

        Recognised keys (case-sensitive in the TOML):
          - demand_base, demand_hi, demand_sigma
          - shelf_life_green_days    -> SHELF_LIFE_DAYS for both green items
          - shelf_life_roasted_days  -> SHELF_LIFE_DAYS for both roasted items
          - shelf_life_days          -> table {item_id = days} (per item)
          - inventory_spoilage_per_day: REMOVED (uniform daily decay was
            replaced by lot expiry); accepted for backward compat but
            ignored with a warning.
          - late_fee_per_day
          - opex                     -> sets ALL roles' DAILY_OPEX_BY_ROLE values
          - farmer_delivery_extra_days
          - return_window_days
          - roast_cost_per_kg, roast_yield, roast_lag_days — overrides
            the COMMODITY recipe (green_coffee_kg → roasted_coffee_kg)
            in ROAST_RECIPES. Specialty-recipe overrides aren't wired
            into TOML yet; edit `ROAST_RECIPES` directly for those.
          - roast_daily_cap_green_kg
          - daily_production_cap     -> table {item_id = kg}: per-farmer daily
            production cap of the produced items it names (applied by
            main._seed_world), e.g. {green_specialty_kg = 0} = commodity only
          - delivery_delay_prob, delivery_loss_prob
          - p_res (sets coffee items' retail_reservation_price — applied at item-build time)
          - initial_cash (every agent's starting cash; default main.INITIAL_CASH)
          - initial_cash_by_role (table {role = cash}; overrides initial_cash for
            the roles it names, e.g. {farmer = 500, roaster = 50000})
          - n_farmers (number of identical farmer seats farmer_A, farmer_B, ...;
            default 2; extra seats are KE farms under cross_border)
          - inventory_cap_kg         -> table {role = kg}: per-run inventory caps
            (`inventory_cap_overrides`, applied by main.build_run to the run's
            BusinessApps and rules prompt; the module-wide
            environment.ROLE_INVENTORY_CAP_KG is left untouched)
        """
        if not self.economy:
            return
        from coffeebench import environment as env_mod

        mapping = {
            "demand_base": ("DEMAND_BASE", float),
            "demand_hi": ("DEMAND_HI", float),
            "demand_sigma": ("DEMAND_SIGMA", float),
            "late_fee_per_day": ("LATE_FEE_PER_DAY", float),
            "farmer_delivery_extra_days": ("FARMER_DELIVERY_EXTRA_DAYS", int),
            "return_window_days": ("RETURN_WINDOW_DAYS", int),
            "roast_daily_cap_green_kg": ("ROAST_DAILY_CAP_GREEN_KG", int),
            "delivery_delay_prob": ("DELIVERY_DELAY_PROB", float),
            "delivery_loss_prob": ("DELIVERY_LOSS_PROB", float),
        }
        # Commodity-recipe override keys → field in ROAST_RECIPES["green_coffee_kg"].
        recipe_mapping = {
            "roast_cost_per_kg": ("labor_cost_per_kg", float),
            "roast_yield": ("yield", float),
            "roast_lag_days": ("lag_days", int),
        }
        for key, value in self.economy.items():
            if key == "inventory_spoilage_per_day":
                print(
                    "[config] WARN: economy.inventory_spoilage_per_day is no "
                    "longer used (spoilage is lot expiry; see shelf_life_*_days) "
                    "— ignored"
                )
                continue
            if key in ("shelf_life_green_days", "shelf_life_roasted_days"):
                prefix = "green_" if key == "shelf_life_green_days" else "roasted_"
                for item_id in env_mod.SHELF_LIFE_DAYS:
                    if item_id.startswith(prefix):
                        env_mod.SHELF_LIFE_DAYS[item_id] = int(value)
                continue
            if key == "shelf_life_days":
                if not isinstance(value, dict):
                    print("[config] WARN: shelf_life_days must be a table (ignored)")
                    continue
                for item_id, days in value.items():
                    env_mod.SHELF_LIFE_DAYS[str(item_id)] = int(days)
                continue
            if key == "opex":
                # Flat opex across all roles.
                for r in env_mod.DAILY_OPEX_BY_ROLE:
                    env_mod.DAILY_OPEX_BY_ROLE[r] = float(value)
                continue
            if key == "inventory_cap_kg":
                # Run-local: see inventory_cap_overrides (read by main.build_run).
                continue
            if key in recipe_mapping:
                field, caster = recipe_mapping[key]
                env_mod.ROAST_RECIPES["green_coffee_kg"][field] = caster(value)
                continue
            if key not in mapping:
                # `p_res` / `initial_cash` / `initial_cash_by_role` / `n_farmers`
                # are handled by main._seed_world
                # (read from `economy` directly); other unknowns are warnings.
                if key not in ("p_res", "initial_cash", "initial_cash_by_role", "n_farmers",
                               "daily_production_cap"):
                    print(f"[config] WARN: unknown economy key '{key}' (ignored)")
                continue
            attr, caster = mapping[key]
            setattr(env_mod, attr, caster(value))


def inventory_cap_overrides(economy: dict | None, warn: bool = True) -> dict[str, int]:
    """`[economy] inventory_cap_kg = {role = kg}` -> `{role: kg}` for ONE run
    (e.g. lift the fixed-demand roasters' cap: KE port holds count as
    in-flight inbound). main.build_run sets it on the run's BusinessApps
    (`BusinessApp.inventory_cap_overrides`, pickled with a checkpoint) and
    passes it to the rules prompt; it never touches the module-wide
    environment.ROLE_INVENTORY_CAP_KG, so runs built one after another in the
    same process keep their own caps. Unknown roles / a non-table are ignored
    with a warning."""
    from coffeebench import environment as env_mod

    value = (economy or {}).get("inventory_cap_kg")
    if value is None:
        return {}
    if not isinstance(value, dict):
        if warn:
            print("[config] WARN: inventory_cap_kg must be a table {role = kg} (ignored)")
        return {}
    out: dict[str, int] = {}
    for role, kg in value.items():
        if str(role) not in env_mod.ROLE_INVENTORY_CAP_KG:
            if warn:
                print(f"[config] WARN: inventory_cap_kg: unknown role '{role}' (ignored)")
            continue
        out[str(role)] = int(kg)
    return out


# `[roaster_bot]` keys (HeuristicRoasterV2Model.configure_roaster_bot). Validated at load
# time so a typo fails loudly instead of silently running the default policy.
ROASTER_BOT_KEYS = ("fixed_demand_kg_per_day", "price_cap", "carry_over_shortfall", "lax_settlement",
                    # farm-war growth loops: buyers respond to quality and ratings
                    "rank_by_quality", "min_seller_stars", "min_seller_ratings")


def _roaster_bot_table(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("[roaster_bot] must be a table")
    unknown = sorted(set(map(str, raw)) - set(ROASTER_BOT_KEYS))
    if unknown:
        raise ValueError(f"[roaster_bot] unknown key(s) {unknown}; valid: {list(ROASTER_BOT_KEYS)}")
    out: dict[str, Any] = {}
    if "fixed_demand_kg_per_day" in raw:
        out["fixed_demand_kg_per_day"] = int(raw["fixed_demand_kg_per_day"])
        if out["fixed_demand_kg_per_day"] < 0:
            raise ValueError("[roaster_bot] fixed_demand_kg_per_day must be >= 0")
    if "price_cap" in raw:
        out["price_cap"] = float(raw["price_cap"])
        if out["price_cap"] <= 0:
            raise ValueError("[roaster_bot] price_cap must be > 0")
    if "min_seller_stars" in raw:
        out["min_seller_stars"] = float(raw["min_seller_stars"])
        if not 0 <= out["min_seller_stars"] <= 5:
            raise ValueError("[roaster_bot] min_seller_stars must be between 0 (off) and 5")
    if "min_seller_ratings" in raw:
        out["min_seller_ratings"] = int(raw["min_seller_ratings"])
        if out["min_seller_ratings"] < 1:
            raise ValueError("[roaster_bot] min_seller_ratings must be >= 1")
    for key in ("carry_over_shortfall", "lax_settlement", "rank_by_quality"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise ValueError(f"[roaster_bot] {key} must be true or false")
            out[key] = raw[key]
    return out

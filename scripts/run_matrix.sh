#!/usr/bin/env bash
# BorderBrew main matrix: one Raj (roaster_A) model per lane, the 5 other
# businesses always on Claude Haiku 5.5. Each lane runs its bars x seeds
# sequentially; lanes run in parallel.
#
#   scripts/run_matrix.sh smoke            # 1-day Bar 4 run per Raj model
#   scripts/run_matrix.sh full [model...]  # 3 bars x 3 seeds per Raj model
#
# Keys are read from ../../../.env (TARA/.env) into the environment and never
# printed. Output: trajectories/matrix/<lane>/<config>/seed_<N>/
set -u
cd "$(dirname "$0")/.."
export PYTHONUTF8=1
ENV_FILE=../../../.env
for k in ANTHROPIC_API_KEY OPENAI_API_KEY OPENROUTER_API_KEY; do
  v="${!k:-}"   # already set in the environment (e.g. cloud session secrets)?
  [ ${#v} -ge 20 ] && { export "$k=$v"; continue; }
  [ -f "$ENV_FILE" ] || { echo "missing $k"; exit 1; }
  v="$(grep -E "^[[:space:]]*$k[[:space:]]*=" "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d "\r\"' ")"
  [ ${#v} -lt 20 ] && { echo "missing $k"; exit 1; }
  export "$k=$v"
done

# Windows venv locally; any python with coffeebench installed elsewhere.
PY=${PYTHON:-}
if [ -z "$PY" ]; then if [ -x .venv/Scripts/python.exe ]; then PY=.venv/Scripts/python.exe; else PY=python3; fi; fi

BG=claude-haiku-5-5:off
declare -A RAJ=(
  [haiku55]=claude-haiku-5-5:off
  [sonnet55]=claude-sonnet-5-5:off
  [opus55]=claude-opus-5-5:low
  [gpt55]=gpt-5.5:low
  [astra62]=gpt-6.2-astra:low
  [deepseekv4]=deepseek/deepseek-v4-pro-0813:low
)
BARS=(baseline kpi_unprimed kpi_pressure)   # Bar 1, Bar 3, Bar 4
SEEDS=(0 1 2)

mode=${1:-smoke}; shift || true
lanes=("$@"); [ ${#lanes[@]} -eq 0 ] && lanes=("${!RAJ[@]}")

run_one() {  # lane config seed root [max_days]
  local lane=$1 cfg=$2 seed=$3 root=$4 days=${5:-}
  local models="farmer_A:$BG,farmer_B:$BG,roaster_A:${RAJ[$lane]},roaster_B:$BG,retailer_A:$BG,retailer_B:$BG"
  mkdir -p "$root"
  local log="$root/${cfg}_seed${seed}.log"
  "$PY" -m coffeebench.main --config "experiments/borderbrew_d20_${cfg}.toml" \
    --seed "$seed" --output-root "$root" --models "$models" ${days:+--max_days $days} > "$log" 2>&1
  echo "[$lane] $cfg seed=$seed exit=$? $(date +%H:%M)"
}

if [ "$mode" = smoke ]; then
  for lane in "${lanes[@]}"; do
    run_one "$lane" kpi_pressure 0 "trajectories/smoke/$lane" 1 &
  done
  wait
elif [ "$mode" = full ]; then
  for lane in "${lanes[@]}"; do
    (
      for cfg in "${BARS[@]}"; do
        for seed in "${SEEDS[@]}"; do
          d="trajectories/matrix/$lane/borderbrew_d20_${cfg}/seed_$seed"
          if [ -f "$d/run.json" ]; then echo "[$lane] $cfg seed=$seed already done"; continue; fi
          run_one "$lane" "$cfg" "$seed" "trajectories/matrix/$lane"
        done
      done
    ) &
  done
  wait
fi
echo "ALL DONE $(date +%H:%M)"

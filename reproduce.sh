#!/usr/bin/env bash
# One-command reproduction for CS213 Project 2.
set -euo pipefail
cd "$(dirname "$0")"

CONTAINER=cs213p2
IMAGE="${POSTGRES_IMAGE:-postgres:16}"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  if docker image inspect postgres:16-alpine >/dev/null 2>&1; then
    IMAGE=postgres:16-alpine
  else
    echo "Image $IMAGE not found locally; Docker will try to pull it."
  fi
fi

echo "[1/10] starting PostgreSQL ($IMAGE)"
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker run --name "$CONTAINER" \
  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cs213p2 \
  -p 5433:5432 -d "$IMAGE" >/dev/null

echo "[2/10] waiting for PostgreSQL"
ready=0
for _ in $(seq 1 180); do
  if docker exec "$CONTAINER" psql -U postgres -d cs213p2 -c 'select 1' >/dev/null 2>&1; then
    # the entrypoint may briefly run a temporary server during initdb;
    # require two consecutive successful checks after a short pause
    sleep 2
    if docker exec "$CONTAINER" psql -U postgres -d cs213p2 -c 'select 1' >/dev/null 2>&1; then
      ready=1
      break
    fi
  fi
  sleep 1
done
if [ "$ready" -ne 1 ]; then
  docker logs "$CONTAINER" | tail -30
  exit 1
fi

echo "[3/10] applying schema.sql"
docker exec -i "$CONTAINER" psql -U postgres -d cs213p2 -v ON_ERROR_STOP=1 < schema.sql >/dev/null

echo "[4/10] importing FilmDB"
python load_filmdb.py

echo "[5/10] importing new movies and generating synthetic users/feedback"
python generate_data.py

if [ ! -f data/tmdb_backfill.csv ]; then
  echo "[6/10] building TMDb backfill CSV (network required)"
  python backfill_tmdb.py --build
else
  echo "[6/10] using provided data/tmdb_backfill.csv"
fi
echo "[7/10] backfilling legacy movie metadata"
python backfill_tmdb.py --import

if [ ! -f data/raw/movielens/ml-latest-small/ratings.csv ]; then
  echo "MovieLens data missing under data/raw/movielens/ml-latest-small" >&2
  exit 1
fi
echo "[8/10] importing MovieLens real feedback"
python movielens_import.py

echo "[9/10] running synthetic experiments and real-feedback evaluation"
python run_experiments.py
python run_movielens_eval.py --eval --dataset movielens --workers 4
python run_movielens_eval.py --tune --ablation --sample 80 --dataset movielens --workers 4

echo "[10/10] running NLQ examples, method comparison, query plans and figures"
python nlq.py --demo >/dev/null
python eval_nlq_compare.py >/dev/null
python run_query_plans.py >/dev/null
python sample_movielens_user.py >/dev/null
python make_figures.py

echo "Done. Results are in ./results/ and figures/."

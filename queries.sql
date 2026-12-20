-- ============================================================================
-- CS213 Project 2 - similarity and recommendation queries
-- ============================================================================
-- Run with psql:
--   psql "$DATABASE_URL" -v movie_id=9863 -v user_id=2 -f queries.sql
-- If a variable is omitted a default sample is used.
-- The Python helpers (run_experiments.py) read the same blocks by their
-- "-- === block_name ===" markers.
-- ============================================================================

\if :{?movie_id}
\else
\set movie_id 9863
\endif
\if :{?user_id}
\else
\set user_id 2
\endif
\if :{?neg_w}
\else
\set neg_w 0.4
\endif
\if :{?cf_w}
\else
\set cf_w 0.7
\endif
\if :{?pop_w}
\else
\set pop_w 0.2
\endif
\if :{?rec_w}
\else
\set rec_w 0.1
\endif
\if :{?alpha}
\else
\set alpha 0.5
\endif
\if :{?seed_limit}
\else
\set seed_limit 50
\endif
\if :{?fallback_limit}
\else
\set fallback_limit 1000
\endif
\if :{?candidate_limit}
\else
\set candidate_limit 1000
\endif
\if :{?w_genre}
\else
\set w_genre 0.45
\endif
\if :{?w_actor}
\else
\set w_actor 0.25
\endif
\if :{?w_director}
\else
\set w_director 0.15
\endif
\if :{?w_year}
\else
\set w_year 0.10
\endif
\if :{?w_country}
\else
\set w_country 0.05
\endif

\echo '=== 1. Movies similar to movie_id' :movie_id '==='

-- === similar_movies ===
WITH target AS (
    SELECT * FROM movie_features WHERE movieid = :movie_id
), candidates AS (
    -- Candidate generation is set-based: shared genres, shared cast/crew, or
    -- same country within three years.  A popular fallback guarantees that a
    -- sparse/legacy movie still returns ten rows.
    SELECT f.movieid
    FROM movie_features f, target t
    WHERE f.movieid <> t.movieid
      AND (f.genre_ids && t.genre_ids
           OR f.actor_ids && t.actor_ids
           OR f.director_ids && t.director_ids)
    UNION
    SELECT f.movieid
    FROM movie_features f, target t
    WHERE f.movieid <> t.movieid
      AND abs(f.release_year - t.release_year) <= 3
      AND f.country_codes && t.country_codes
    UNION
    (SELECT movieid FROM movies
     ORDER BY vote_count DESC NULLS LAST, movieid
     LIMIT 100)
)
SELECT m.movieid,
       m.title,
       m.release_year,
       m.vote_count,
       string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres,
       movie_similarity(t.movieid, m.movieid)              AS similarity
FROM candidates c
JOIN movies m          ON m.movieid = c.movieid
CROSS JOIN target t
LEFT JOIN movie_genres mg ON mg.movieid = m.movieid
LEFT JOIN genres g        ON g.genre_id = mg.genre_id
WHERE m.movieid <> :movie_id
GROUP BY m.movieid, m.title, m.release_year, m.vote_count, t.movieid
ORDER BY similarity DESC, m.vote_count DESC NULLS LAST, m.movieid
LIMIT 10;

\echo '=== 2. Top-10 recommendations for user_id' :user_id '==='

-- === recommend ===
WITH pos AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = 1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), neg AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = -1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), seen AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND NOT is_test
), seeds AS (
    SELECT movieid, 1 AS sign FROM pos
    UNION ALL
    SELECT movieid, -1 AS sign FROM neg
), candidate_pool AS (
    -- 1) share a genre with a liked movie
    SELECT mg.movieid
    FROM movie_genres mg
    WHERE mg.genre_id IN (
        SELECT genre_id FROM movie_genres WHERE movieid IN (SELECT movieid FROM pos)
    )
    UNION
    -- 2) share an actor or director with a liked movie
    SELECT c2.movieid
    FROM credits c1
    JOIN credits c2
      ON c2.peopleid = c1.peopleid
     AND c2.credited_as = c1.credited_as
    WHERE c1.movieid IN (SELECT movieid FROM pos)
    UNION
    -- 3) cold-start / exploration fallback
    (SELECT movieid FROM movies
     WHERE movieid NOT IN (SELECT movieid FROM seen)
     ORDER BY vote_count DESC NULLS LAST, movieid
     LIMIT :fallback_limit)
), cand AS (
    -- Keep the candidate pool bounded before the pairwise similarity join.
    -- Rank by the number of genres shared with the user's positive seeds,
    -- then by popularity.  This keeps genre-relevant new movies in the
    -- candidate set instead of letting old popular movies crowd them out.
    SELECT cp.movieid
    FROM candidate_pool cp
    JOIN movies m ON m.movieid = cp.movieid
    WHERE cp.movieid NOT IN (SELECT movieid FROM seen)
    ORDER BY (
        SELECT count(*)
        FROM movie_genres mg
        WHERE mg.movieid = cp.movieid
          AND mg.genre_id IN (
              SELECT genre_id FROM movie_genres
              WHERE movieid IN (SELECT movieid FROM pos)
          )
    ) DESC, m.vote_count DESC NULLS LAST, cp.movieid
    LIMIT :candidate_limit
), pair AS (
    -- Similarity is expanded in bulk (one join to movie_features per seed)
    -- instead of one function call per pair; this is ~15x faster.
    SELECT c.movieid, s.sign,
           round(((
               :w_genre * array_jaccard_int(fc.genre_ids, fs.genre_ids)
             + :w_actor * array_jaccard_int(fc.actor_ids, fs.actor_ids)
             + :w_director * array_jaccard_int(fc.director_ids, fs.director_ids)
             + :w_year * greatest(0, 1 - abs(fc.release_year - fs.release_year) / 30.0)
             + :w_country * array_jaccard(fc.country_codes, fs.country_codes)
           ) / NULLIF(:w_genre + :w_actor + :w_director + :w_year + :w_country, 0))::numeric, 4) AS sim
    FROM cand c
    JOIN movie_features fc ON fc.movieid = c.movieid
    CROSS JOIN seeds s
    JOIN movie_features fs ON fs.movieid = s.movieid
), agg AS (
    -- Positive evidence minus :neg_w * negative evidence.  Averages keep the
    -- collaborative score on a 0..1 scale regardless of feedback volume.
    SELECT movieid,
           COALESCE(SUM(sim) FILTER (WHERE sign = 1)
                    / NULLIF(count(*) FILTER (WHERE sign = 1), 0), 0)
           - :neg_w * COALESCE(SUM(sim) FILTER (WHERE sign = -1)
                            / NULLIF(count(*) FILTER (WHERE sign = -1), 0), 0) AS cf
    FROM pair
    GROUP BY movieid
), maxv AS (
    SELECT ln(1 + max(vote_count)) AS mv FROM movies
), scored AS (
    SELECT c.movieid,
           m.title,
           m.release_year,
           m.vote_count,
           :cf_w * COALESCE(a.cf, 0)
           + :pop_w * ln(1 + COALESCE(m.vote_count, 0)) / (SELECT mv FROM maxv)
           + :rec_w * greatest(0, 1 - (extract(year from current_date) - m.release_year) / 30.0)
             AS score,
           COALESCE(a.cf, 0) AS cf_score,
           ln(1 + COALESCE(m.vote_count, 0)) / (SELECT mv FROM maxv) AS popularity_score,
           greatest(0, 1 - (extract(year from current_date) - m.release_year) / 30.0) AS recency_score
    FROM cand c
    JOIN movies m       ON m.movieid = c.movieid
    LEFT JOIN agg a     ON a.movieid = c.movieid
)
SELECT s.movieid,
       s.title,
       s.release_year,
       string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres,
       round(s.score::numeric, 4)           AS score,
       round(s.cf_score::numeric, 4)        AS cf_score,
       round(s.popularity_score::numeric, 4) AS popularity_score,
       round(s.recency_score::numeric, 4)    AS recency_score,
       s.vote_count
FROM scored s
LEFT JOIN movie_genres mg ON mg.movieid = s.movieid
LEFT JOIN genres g        ON g.genre_id = mg.genre_id
GROUP BY s.movieid, s.title, s.release_year, s.vote_count,
         s.score, s.cf_score, s.popularity_score, s.recency_score
ORDER BY s.score DESC, s.vote_count DESC NULLS LAST, s.movieid
LIMIT 10;

\echo '=== 3. Popularity baseline (no personalisation) ==='

-- === recommend_item_cf ===
WITH pos AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = 1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), neg AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = -1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), seen AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND NOT is_test
), seeds AS (
    SELECT movieid, 1 AS sign FROM pos
    UNION ALL
    SELECT movieid, -1 AS sign FROM neg
), candidate_pool AS (
    SELECT i AS movieid FROM item_similarity WHERE j IN (SELECT movieid FROM pos)
    UNION
    SELECT j AS movieid FROM item_similarity WHERE i IN (SELECT movieid FROM pos)
    UNION
    (SELECT movieid FROM movies
     WHERE movieid NOT IN (SELECT movieid FROM seen)
     ORDER BY vote_count DESC NULLS LAST, movieid
     LIMIT :fallback_limit)
), cand AS (
    SELECT movieid FROM candidate_pool
    WHERE movieid NOT IN (SELECT movieid FROM seen)
), pair AS (
    SELECT c.movieid, s.sign, COALESCE(sim.sim, 0) AS sim
    FROM cand c
    CROSS JOIN seeds s
    LEFT JOIN item_similarity sim
      ON sim.i = LEAST(c.movieid, s.movieid)
     AND sim.j = GREATEST(c.movieid, s.movieid)
), agg AS (
    SELECT movieid,
           COALESCE(AVG(sim) FILTER (WHERE sign = 1), 0)
           - :neg_w * COALESCE(AVG(sim) FILTER (WHERE sign = -1), 0) AS cf
    FROM pair
    GROUP BY movieid
), maxv AS (
    SELECT ln(1 + max(vote_count)) AS mv FROM movies
), scored AS (
    SELECT c.movieid, m.title, m.release_year, m.vote_count,
           :cf_w * COALESCE(a.cf, 0)
           + :pop_w * ln(1 + COALESCE(m.vote_count, 0)) / (SELECT mv FROM maxv)
           + :rec_w * greatest(0, 1 - (extract(year from current_date) - m.release_year) / 30.0)
             AS score,
           COALESCE(a.cf, 0) AS cf_score
    FROM cand c
    JOIN movies m ON m.movieid = c.movieid
    LEFT JOIN agg a ON a.movieid = c.movieid
)
SELECT s.movieid, s.title, s.release_year,
       string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres,
       round(s.score::numeric, 4) AS score,
       round(s.cf_score::numeric, 4) AS cf_score,
       s.vote_count
FROM scored s
LEFT JOIN movie_genres mg ON mg.movieid = s.movieid
LEFT JOIN genres g ON g.genre_id = mg.genre_id
GROUP BY s.movieid, s.title, s.release_year, s.vote_count, s.score, s.cf_score
ORDER BY s.score DESC, s.vote_count DESC NULLS LAST, s.movieid
LIMIT 10;

-- === recommend_hybrid ===
WITH pos AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = 1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), neg AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND sentiment = -1 AND NOT is_test
    ORDER BY rated_at DESC
    LIMIT :seed_limit
), seen AS (
    SELECT movieid FROM feedback
    WHERE user_id = :user_id AND NOT is_test
), seeds AS (
    SELECT movieid, 1 AS sign FROM pos
    UNION ALL
    SELECT movieid, -1 AS sign FROM neg
), content_candidates AS (
    SELECT f.movieid
    FROM movie_features f
    WHERE EXISTS (
        SELECT 1 FROM pos p
        JOIN movie_features fp ON fp.movieid = p.movieid
        WHERE f.movieid <> p.movieid
          AND (f.genre_ids && fp.genre_ids
               OR f.actor_ids && fp.actor_ids
               OR f.director_ids && fp.director_ids)
    )
    UNION
    (SELECT movieid FROM movies
     WHERE movieid NOT IN (SELECT movieid FROM seen)
     ORDER BY vote_count DESC NULLS LAST, movieid
     LIMIT 100)
), item_candidates AS (
    SELECT i AS movieid FROM item_similarity WHERE j IN (SELECT movieid FROM pos)
    UNION
    SELECT j AS movieid FROM item_similarity WHERE i IN (SELECT movieid FROM pos)
), candidate_pool AS (
    SELECT movieid FROM content_candidates
    UNION
    SELECT movieid FROM item_candidates
    UNION
    (SELECT movieid FROM movies
     WHERE movieid NOT IN (SELECT movieid FROM seen)
     ORDER BY vote_count DESC NULLS LAST, movieid
     LIMIT :fallback_limit)
), cand AS (
    SELECT cp.movieid
    FROM candidate_pool cp
    JOIN movies m ON m.movieid = cp.movieid
    WHERE cp.movieid NOT IN (SELECT movieid FROM seen)
    ORDER BY (
        SELECT count(*)
        FROM movie_genres mg
        WHERE mg.movieid = cp.movieid
          AND mg.genre_id IN (
              SELECT genre_id FROM movie_genres
              WHERE movieid IN (SELECT movieid FROM pos)
          )
    ) DESC, m.vote_count DESC NULLS LAST, cp.movieid
    LIMIT :candidate_limit
), pair AS (
    SELECT c.movieid, s.sign,
           :alpha * (
               :w_genre * array_jaccard_int(fc.genre_ids, fs.genre_ids)
             + :w_actor * array_jaccard_int(fc.actor_ids, fs.actor_ids)
             + :w_director * array_jaccard_int(fc.director_ids, fs.director_ids)
             + :w_year * greatest(0, 1 - abs(fc.release_year - fs.release_year) / 30.0)
             + :w_country * array_jaccard(fc.country_codes, fs.country_codes)
           ) / NULLIF(:w_genre + :w_actor + :w_director + :w_year + :w_country, 0)
           + (1 - :alpha) * COALESCE(sim.sim, 0) AS sim
    FROM cand c
    CROSS JOIN seeds s
    JOIN movie_features fc ON fc.movieid = c.movieid
    JOIN movie_features fs ON fs.movieid = s.movieid
    LEFT JOIN item_similarity sim
      ON sim.i = LEAST(c.movieid, s.movieid)
     AND sim.j = GREATEST(c.movieid, s.movieid)
), agg AS (
    SELECT movieid,
           COALESCE(AVG(sim) FILTER (WHERE sign = 1), 0)
           - :neg_w * COALESCE(AVG(sim) FILTER (WHERE sign = -1), 0) AS cf
    FROM pair
    GROUP BY movieid
), maxv AS (
    SELECT ln(1 + max(vote_count)) AS mv FROM movies
), scored AS (
    SELECT c.movieid, m.title, m.release_year, m.vote_count,
           :cf_w * COALESCE(a.cf, 0)
           + :pop_w * ln(1 + COALESCE(m.vote_count, 0)) / (SELECT mv FROM maxv)
           + :rec_w * greatest(0, 1 - (extract(year from current_date) - m.release_year) / 30.0)
             AS score,
           COALESCE(a.cf, 0) AS cf_score
    FROM cand c
    JOIN movies m ON m.movieid = c.movieid
    LEFT JOIN agg a ON a.movieid = c.movieid
)
SELECT s.movieid, s.title, s.release_year,
       string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres,
       round(s.score::numeric, 4) AS score,
       round(s.cf_score::numeric, 4) AS cf_score,
       s.vote_count
FROM scored s
LEFT JOIN movie_genres mg ON mg.movieid = s.movieid
LEFT JOIN genres g ON g.genre_id = mg.genre_id
GROUP BY s.movieid, s.title, s.release_year, s.vote_count, s.score, s.cf_score
ORDER BY s.score DESC, s.vote_count DESC NULLS LAST, s.movieid
LIMIT 10;

-- === popular_baseline ===
SELECT m.movieid, m.title, m.release_year, m.vote_count
FROM movies m
WHERE m.movieid NOT IN (
    SELECT movieid FROM feedback WHERE user_id = :user_id AND NOT is_test
)
ORDER BY m.vote_count DESC NULLS LAST, m.movieid
LIMIT 10;

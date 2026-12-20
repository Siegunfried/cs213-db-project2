-- ============================================================================
-- CS213 Project 2 - Enhanced FilmDB schema (PostgreSQL 16)
-- ============================================================================
-- Changes relative to the original FilmDB:
--   1. movies.country (single-valued) is replaced by the many-to-many table
--      movie_countries.  This removes a multi-valued dependency and lets a
--      co-production belong to several countries (1NF/2NF/3NF).
--   2. movies gains overview, original_title, rating, vote_count, popularity,
--      source and external_id so that imported movies are traceable and can be
--      de-duplicated.  UNIQUE(source, external_id) makes repeated imports
--      idempotent.
--   3. New genres + movie_genres tables.  The original FilmDB had no genres.
--   4. people.born becomes nullable (public datasets do not always provide a
--      birth year) and people gains tmdb_id/full_name.  The original
--      UNIQUE(surname, first_name) is removed because names are not keys.
--   5. credits gains character_name and credit_order (acting role metadata).
--   6. users + feedback (sentiment = +1 like / -1 dislike) are added for the
--      recommender.  is_test marks held-out likes used only for evaluation.
--   7. forum_* tables, alt_titles, films_francais and person_merges are kept
--      from the original database.  The derived movie_title_ft_index2 table is
--      dropped and replaced by a GIN full-text index on movies.search_vector.
--   8. Indexes are added for the similarity/recommendation joins.
-- ============================================================================

BEGIN;

-- intarray provides fast int[] intersection (&) and icount().
CREATE EXTENSION IF NOT EXISTS intarray;

DROP MATERIALIZED VIEW IF EXISTS movie_features CASCADE;
DROP TABLE IF EXISTS tmdb_backfill CASCADE;
DROP TABLE IF EXISTS feedback CASCADE;
DROP TABLE IF EXISTS users CASCADE;
DROP TABLE IF EXISTS movie_genres CASCADE;
DROP TABLE IF EXISTS genres CASCADE;
DROP TABLE IF EXISTS movie_countries CASCADE;
DROP TABLE IF EXISTS credits CASCADE;
DROP TABLE IF EXISTS people CASCADE;
DROP TABLE IF EXISTS alt_titles CASCADE;
DROP TABLE IF EXISTS movies CASCADE;
DROP TABLE IF EXISTS countries CASCADE;
DROP TABLE IF EXISTS forum_posts CASCADE;
DROP TABLE IF EXISTS forum_topics CASCADE;
DROP TABLE IF EXISTS forum_members CASCADE;
DROP TABLE IF EXISTS films_francais CASCADE;
DROP TABLE IF EXISTS person_merges CASCADE;

-- ---------------------------------------------------------------------------
-- Reference data
-- ---------------------------------------------------------------------------
CREATE TABLE countries (
    country_code char(2) PRIMARY KEY
        CONSTRAINT country_code_length CHECK (length(country_code) = 2),
    country_name varchar(100) NOT NULL UNIQUE,
    continent    varchar(20)  NOT NULL
        CONSTRAINT continent_length CHECK (length(continent) <= 20)
);

CREATE TABLE genres (
    genre_id serial PRIMARY KEY,
    name     varchar(50) NOT NULL UNIQUE
);

-- ---------------------------------------------------------------------------
-- Core entities
-- ---------------------------------------------------------------------------
CREATE TABLE movies (
    movieid       serial PRIMARY KEY,
    title         varchar(300) NOT NULL,
    original_title varchar(300),
    release_year  smallint NOT NULL
        CONSTRAINT release_year_range CHECK (release_year BETWEEN 1888 AND 2100),
    runtime       smallint
        CONSTRAINT runtime_positive CHECK (runtime IS NULL OR runtime BETWEEN 1 AND 600),
    overview      text,
    rating        numeric(3,1)
        CONSTRAINT rating_range CHECK (rating IS NULL OR rating BETWEEN 0 AND 10),
    vote_count    integer
        CONSTRAINT vote_count_nonnegative CHECK (vote_count IS NULL OR vote_count >= 0),
    popularity    numeric(12,3),
    source        varchar(32) NOT NULL DEFAULT 'filmdb',
    external_id   varchar(64),
    created_at    timestamptz NOT NULL DEFAULT now(),
    search_vector tsvector GENERATED ALWAYS AS (
        to_tsvector('simple',
            coalesce(title, '') || ' ' ||
            coalesce(original_title, '') || ' ' ||
            coalesce(overview, ''))
    ) STORED,
    CONSTRAINT movie_external_id_traceable
        CHECK (source = 'filmdb' OR external_id IS NOT NULL),
    CONSTRAINT movie_source_external_unique UNIQUE (source, external_id)
);

CREATE TABLE movie_genres (
    movieid  integer NOT NULL REFERENCES movies(movieid) ON DELETE CASCADE,
    genre_id integer NOT NULL REFERENCES genres(genre_id) ON DELETE CASCADE,
    PRIMARY KEY (movieid, genre_id)
);

-- One row per movie/country pair.  is_primary marks the production country
-- used when a single country must be displayed.
CREATE TABLE movie_countries (
    movieid      integer NOT NULL REFERENCES movies(movieid) ON DELETE CASCADE,
    country_code char(2) NOT NULL REFERENCES countries(country_code),
    is_primary   boolean NOT NULL DEFAULT false,
    PRIMARY KEY (movieid, country_code)
);
CREATE UNIQUE INDEX movie_countries_one_primary
    ON movie_countries(movieid) WHERE is_primary;
CREATE INDEX movie_countries_country_idx ON movie_countries(country_code);

CREATE TABLE people (
    peopleid   serial PRIMARY KEY,
    first_name varchar(100),
    surname    varchar(100) NOT NULL,
    born       smallint,
    died       smallint,
    gender     char(1) NOT NULL DEFAULT '?'
        CONSTRAINT gender_value CHECK (gender IN ('M', 'F', '?')),
    tmdb_id    integer UNIQUE,
    source     varchar(32) NOT NULL DEFAULT 'filmdb',
    full_name  text GENERATED ALWAYS AS (
        trim(both ' ' FROM coalesce(first_name, '') || ' ' || surname)
    ) STORED
);
CREATE INDEX people_name_idx ON people (lower(first_name), lower(surname));
CREATE INDEX people_full_name_idx ON people (lower(full_name));

CREATE TABLE credits (
    movieid        integer NOT NULL REFERENCES movies(movieid) ON DELETE CASCADE,
    peopleid       integer NOT NULL REFERENCES people(peopleid) ON DELETE CASCADE,
    credited_as    char(1) NOT NULL
        CONSTRAINT credited_as_value CHECK (credited_as IN ('A', 'D')),
    character_name varchar(300),
    credit_order   smallint,
    PRIMARY KEY (movieid, peopleid, credited_as)
);
CREATE INDEX credits_people_idx ON credits(peopleid, credited_as);
CREATE INDEX credits_movie_idx  ON credits(movieid, credited_as);

CREATE TABLE alt_titles (
    titleid  serial PRIMARY KEY,
    movieid  integer REFERENCES movies(movieid) ON DELETE CASCADE,
    title    varchar(300) NOT NULL,
    language varchar(10),
    UNIQUE (movieid, title)
);
CREATE INDEX alt_titles_title_idx ON alt_titles (lower(title));

CREATE TABLE films_francais (
    titre varchar(100) NOT NULL,
    annee integer NOT NULL,
    PRIMARY KEY (titre, annee)
);

-- Data-cleaning provenance from the original dump (kept for auditability).
CREATE TABLE person_merges (
    id           integer PRIMARY KEY,
    should_be_id integer NOT NULL
);

-- ---------------------------------------------------------------------------
-- Forum tables retained from the original FilmDB
-- ---------------------------------------------------------------------------
CREATE TABLE forum_members (
    memberid   integer PRIMARY KEY,
    name       varchar(30) NOT NULL UNIQUE,
    registered date NOT NULL
);
CREATE TABLE forum_topics (
    topicid   integer PRIMARY KEY,
    post_date date NOT NULL,
    memberid  integer NOT NULL REFERENCES forum_members(memberid),
    message   text NOT NULL
);
CREATE TABLE forum_posts (
    topicid   integer NOT NULL REFERENCES forum_topics(topicid),
    postid    integer PRIMARY KEY,
    post_date date NOT NULL,
    memberid  integer NOT NULL REFERENCES forum_members(memberid),
    ancestry  varchar(1000),
    message   text NOT NULL
);

-- ---------------------------------------------------------------------------
-- Recommendation entities
-- ---------------------------------------------------------------------------
CREATE TABLE users (
    user_id      serial PRIMARY KEY,
    username     varchar(50) NOT NULL UNIQUE,
    display_name varchar(100) NOT NULL,
    country_code char(2) REFERENCES countries(country_code),
    created_at   timestamptz NOT NULL DEFAULT now(),
    is_synthetic boolean NOT NULL DEFAULT true
);

CREATE TABLE feedback (
    user_id    integer NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    movieid    integer NOT NULL REFERENCES movies(movieid) ON DELETE CASCADE,
    sentiment  smallint NOT NULL
        CONSTRAINT sentiment_value CHECK (sentiment IN (-1, 1)),
    rated_at   timestamptz NOT NULL DEFAULT now(),
    source     varchar(20) NOT NULL DEFAULT 'seed',
    is_test    boolean NOT NULL DEFAULT false,
    PRIMARY KEY (user_id, movieid)
);
CREATE INDEX feedback_user_idx  ON feedback(user_id, sentiment) WHERE NOT is_test;
CREATE INDEX feedback_movie_idx ON feedback(movieid);

-- Provenance table for the TMDb duplicate rows used to backfill legacy
-- FilmDB movies.  The import script fills it from data/tmdb_backfill.csv.
CREATE TABLE tmdb_backfill (
    movieid    integer PRIMARY KEY REFERENCES movies(movieid) ON DELETE CASCADE,
    tmdb_id    text,
    overview   text,
    rating     numeric(3,1),
    vote_count integer,
    popularity numeric(12,3),
    runtime    smallint,
    genres     jsonb NOT NULL DEFAULT '[]'::jsonb,
    countries  jsonb NOT NULL DEFAULT '[]'::jsonb,
    directors  jsonb NOT NULL DEFAULT '[]'::jsonb,
    actors     jsonb NOT NULL DEFAULT '[]'::jsonb,
    imported_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Indexes for lookups / similarity / recommendations
-- ---------------------------------------------------------------------------
CREATE INDEX movies_year_idx        ON movies(release_year);
CREATE INDEX movies_rating_idx      ON movies(rating DESC NULLS LAST, vote_count DESC NULLS LAST);
CREATE INDEX movies_title_lower_idx ON movies(lower(title));
CREATE INDEX movies_search_idx      ON movies USING gin(search_vector);
CREATE INDEX movie_genres_genre_idx ON movie_genres(genre_id);
CREATE INDEX movie_genres_movie_idx ON movie_genres(movieid);

-- ---------------------------------------------------------------------------
-- Derived feature table used by the SQL similarity functions
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW movie_features AS
SELECT m.movieid,
       m.release_year,
       COALESCE((SELECT array_agg(DISTINCT mg.genre_id ORDER BY mg.genre_id)
                 FROM movie_genres mg WHERE mg.movieid = m.movieid), '{}'::int[]) AS genre_ids,
       COALESCE((SELECT array_agg(DISTINCT c.peopleid ORDER BY c.peopleid)
                 FROM credits c WHERE c.movieid = m.movieid AND c.credited_as = 'D'), '{}'::int[]) AS director_ids,
       COALESCE((SELECT array_agg(DISTINCT c.peopleid ORDER BY c.peopleid)
                 FROM credits c WHERE c.movieid = m.movieid AND c.credited_as = 'A'), '{}'::int[]) AS actor_ids,
       COALESCE((SELECT array_agg(DISTINCT mc.country_code::text ORDER BY mc.country_code::text)
                 FROM movie_countries mc WHERE mc.movieid = m.movieid), '{}'::text[]) AS country_codes
FROM movies m;

CREATE UNIQUE INDEX movie_features_pk ON movie_features(movieid);
CREATE INDEX movie_features_genres_idx    ON movie_features USING gin(genre_ids);
CREATE INDEX movie_features_directors_idx ON movie_features USING gin(director_ids);
CREATE INDEX movie_features_actors_idx    ON movie_features USING gin(actor_ids);
CREATE INDEX movie_features_countries_idx ON movie_features USING gin(country_codes);

-- ---------------------------------------------------------------------------
-- Item-item collaborative similarity (positive co-likes only)
-- ---------------------------------------------------------------------------
-- The similarity is precomputed once per feedback import.  The Item-CF and
-- hybrid recommenders then join this view instead of rebuilding the full
-- co-occurrence matrix for every user.  The +5 shrinkage keeps a single
-- co-like from producing a similarity of 1.
DROP MATERIALIZED VIEW IF EXISTS item_similarity CASCADE;
CREATE MATERIALIZED VIEW item_similarity AS
WITH all_pos AS (
    SELECT user_id, movieid
    FROM feedback
    WHERE sentiment = 1 AND NOT is_test
), item_counts AS (
    SELECT movieid, count(*) AS n
    FROM all_pos
    GROUP BY movieid
), cooc AS (
    SELECT a.movieid AS i, b.movieid AS j, count(*) AS c
    FROM all_pos a
    JOIN all_pos b
      ON b.user_id = a.user_id
     AND a.movieid < b.movieid
    GROUP BY a.movieid, b.movieid
)
SELECT i, j,
       c::numeric / (sqrt(ni.n::numeric * nj.n::numeric) + 5.0) AS sim
FROM cooc
JOIN item_counts ni ON ni.movieid = i
JOIN item_counts nj ON nj.movieid = j;

CREATE UNIQUE INDEX item_similarity_pk ON item_similarity(i, j);
CREATE INDEX item_similarity_i_idx ON item_similarity(i);
CREATE INDEX item_similarity_j_idx ON item_similarity(j);

-- ---------------------------------------------------------------------------
-- Similarity helpers (pure SQL, deterministic)
-- ---------------------------------------------------------------------------
CREATE FUNCTION array_jaccard(a anyarray, b anyarray)
RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    -- Both arrays contain distinct values, so |A union B| can be derived from
    -- |A| + |B| - |A intersect B| without materialising a UNION.
    SELECT CASE
        WHEN cardinality(a) + cardinality(b) = 0 THEN 0
        ELSE s.inter::numeric / NULLIF(cardinality(a) + cardinality(b) - s.inter, 0)
    END
    FROM (SELECT count(*) AS inter FROM unnest(a) x WHERE x = ANY(b)) s
$$;

-- Weighted similarity in [0, 1]:
--   0.45 * genre Jaccard + 0.25 * actor Jaccard + 0.15 * director Jaccard
-- + 0.10 * year closeness + 0.05 * country Jaccard.
-- Missing features contribute 0 (documented in report.md).
CREATE FUNCTION array_jaccard_int(a int[], b int[])
RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN cardinality(a) + cardinality(b) = 0 THEN 0
        ELSE icount(a & b)::numeric
             / NULLIF(cardinality(a) + cardinality(b) - icount(a & b), 0)
    END
$$;

CREATE FUNCTION movie_similarity(a integer, b integer)
RETURNS numeric
LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT round((
        0.45 * array_jaccard_int(fa.genre_ids, fb.genre_ids)
      + 0.25 * array_jaccard_int(fa.actor_ids, fb.actor_ids)
      + 0.15 * array_jaccard_int(fa.director_ids, fb.director_ids)
      + 0.10 * greatest(0, 1 - abs(fa.release_year - fb.release_year) / 30.0)
      + 0.05 * array_jaccard(fa.country_codes, fb.country_codes)
    )::numeric, 4)
    FROM movie_features fa, movie_features fb
    WHERE fa.movieid = LEAST(a, b)
      AND fb.movieid = GREATEST(a, b)
$$;

COMMIT;

# Enhanced FilmDB — ER Diagram, Keys and Functional Dependencies

## 1. ER diagram (Mermaid)

```mermaid
erDiagram
    COUNTRIES ||--o{ MOVIE_COUNTRIES : "production country"
    MOVIES ||--o{ MOVIE_COUNTRIES : "has"
    MOVIES ||--o{ MOVIE_GENRES : "classified as"
    GENRES ||--o{ MOVIE_GENRES : "contains"
    MOVIES ||--o{ CREDITS : "credit"
    PEOPLE ||--o{ CREDITS : "works on"
    MOVIES ||--o{ ALT_TITLES : "also known as"
    COUNTRIES ||--o{ USERS : "home country"
    USERS ||--o{ FEEDBACK : "gives"
    MOVIES ||--o{ FEEDBACK : "receives"
    FORUM_MEMBERS ||--o{ FORUM_TOPICS : "starts"
    FORUM_TOPICS ||--o{ FORUM_POSTS : "contains"
    FORUM_MEMBERS ||--o{ FORUM_POSTS : "writes"

    COUNTRIES {
        char2 country_code PK
        varchar country_name UK
        varchar continent
    }
    MOVIES {
        int movieid PK
        varchar title
        varchar original_title
        smallint release_year
        smallint runtime
        text overview
        numeric rating
        int vote_count
        numeric popularity
        varchar source
        varchar external_id UK
    }
    MOVIE_COUNTRIES {
        int movieid PK_FK
        char2 country_code PK_FK
        boolean is_primary
    }
    GENRES {
        int genre_id PK
        varchar name UK
    }
    MOVIE_GENRES {
        int movieid PK_FK
        int genre_id PK_FK
    }
    PEOPLE {
        int peopleid PK
        varchar first_name
        varchar surname
        smallint born
        smallint died
        char1 gender
        int tmdb_id UK
        text full_name
    }
    CREDITS {
        int movieid PK_FK
        int peopleid PK_FK
        char1 credited_as PK
        varchar character_name
        smallint credit_order
    }
    ALT_TITLES {
        int titleid PK
        int movieid FK
        varchar title
        varchar language
    }
    USERS {
        int user_id PK
        varchar username UK
        varchar display_name
        char2 country_code FK
        boolean is_synthetic
    }
    FEEDBACK {
        int user_id PK_FK
        int movieid PK_FK
        smallint sentiment
        timestamptz rated_at
        boolean is_test
    }
    FORUM_MEMBERS {
        int memberid PK
        varchar name UK
        date registered
    }
    FORUM_TOPICS {
        int topicid PK
        date post_date
        int memberid FK
        text message
    }
    FORUM_POSTS {
        int postid PK
        int topicid FK
        int memberid FK
        date post_date
        text message
    }
```

`person_merges(id, should_be_id)` and `films_francais(titre, annee)` are retained as legacy/audit tables and are not drawn to keep the diagram readable.

## 2. Keys

| Relation | Primary key | Candidate / unique keys | Foreign keys |
|---|---|---|---|
| `countries` | `country_code` | `country_name` | — |
| `movies` | `movieid` | `(source, external_id)` | — |
| `movie_countries` | `(movieid, country_code)` | partial unique `movieid WHERE is_primary` | `movieid → movies`, `country_code → countries` |
| `genres` | `genre_id` | `name` | — |
| `movie_genres` | `(movieid, genre_id)` | — | both columns |
| `people` | `peopleid` | `tmdb_id` | — |
| `credits` | `(movieid, peopleid, credited_as)` | — | `movieid`, `peopleid` |
| `alt_titles` | `titleid` | `(movieid, title)` | `movieid` |
| `users` | `user_id` | `username` | `country_code` |
| `feedback` | `(user_id, movieid)` | — | `user_id`, `movieid` |
| `forum_members` | `memberid` | `name` | — |
| `forum_topics` | `topicid` | — | `memberid` |
| `forum_posts` | `postid` | — | `topicid`, `memberid` |

`credits.credited_as` is `'A'` (actor) or `'D'` (director); a person may appear in both roles for the same movie. `feedback.sentiment` is `+1` (like) or `-1` (dislike).

## 3. Main functional dependencies

Notation: `X → Y` means X functionally determines Y; `UK` = candidate key.

**countries**
- `country_code → country_name, continent`
- `country_name → country_code, continent` (UK)

**movies**
- `movieid → title, original_title, release_year, runtime, overview, rating, vote_count, popularity, source, external_id`
- `(source, external_id) → movieid, title, original_title, release_year, runtime, overview, rating, vote_count, popularity` (UK; `external_id` is NULL only for the original FilmDB rows)

**movie_countries**
- `(movieid, country_code) → is_primary`
- Business rule: at most one `is_primary = true` per movie, enforced by a partial unique index.

**genres / movie_genres**
- `genre_id → name`
- `name → genre_id`
- `(movieid, genre_id)` has no non-key attributes (pure linking table).

**people**
- `peopleid → first_name, surname, born, died, gender, tmdb_id, source, full_name`
- `tmdb_id → peopleid` (UK, NULL for original FilmDB rows and Wikidata-only people)

**credits**
- `(movieid, peopleid, credited_as) → character_name, credit_order`

**alt_titles**
- `titleid → movieid, title, language`
- `(movieid, title) → titleid, language` (UK)

**users / feedback**
- `user_id → username, display_name, country_code, created_at, is_synthetic`
- `username → user_id`
- `(user_id, movieid) → sentiment, rated_at, source, is_test`

**forum tables**
- `memberid → name, registered`
- `topicid → post_date, memberid, message`
- `postid → topicid, post_date, memberid, ancestry, message`

## 4. Why the schema is in 1NF, 2NF and 3NF

**1NF.** Every column is atomic. Multi-valued facts are moved to linking tables: a movie has many genres (`movie_genres`), many production countries (`movie_countries`), many credits (`credits`) and many alternative titles (`alt_titles`). There are no repeating groups or comma-separated lists in a column.

**2NF.** Every table has a primary key; all non-key attributes depend on the *whole* key:
- `credits.character_name/credit_order` depend on the full `(movieid, peopleid, credited_as)`, not on `movieid` or `peopleid` alone.
- `movie_countries.is_primary` depends on the full `(movieid, country_code)`.
- `feedback.sentiment/rated_at/is_test` depend on the full `(user_id, movieid)`.
- `movie_genres` has no non-key attributes, so no partial dependency can exist.

**3NF.** No non-key attribute determines another non-key attribute:
- In `movies`, `source/external_id` is a candidate key, not a non-key attribute; `title`, `release_year`, etc. depend directly on the movie.
- In `people`, `tmdb_id` is an alternate key; `full_name` is a generated column derived only from the key row's `first_name/surname`.
- In `users`, `username` is an alternate key; no non-key attribute (e.g. display name) determines country or creation time.
- Country name/continent live only in `countries` and are referenced by code, avoiding the transitive dependency `movieid → country_code → country_name, continent` that a naïve wide `movies` table would have.
- Genre names live only in `genres`; `movie_genres` stores only the two keys.

## 5. Changes relative to the original FilmDB

1. **Country is now many-to-many.** Original `movies.country` allowed exactly one country. It is replaced by `movie_countries` with an `is_primary` flag. This removes a multi-valued dependency and supports co-productions.
2. **Genres added.** Original FilmDB had no genre information at all. `genres` + `movie_genres` are new.
3. **Movie metadata added.** `original_title`, `overview`, `rating`, `vote_count`, `popularity`, `source`, `external_id`, `created_at`, plus a generated full-text `search_vector`.
4. **People extended.** `born` is now nullable (public datasets do not always provide birth dates), `tmdb_id` and generated `full_name` were added, and the original `UNIQUE(surname, first_name)` was removed because names are not identifiers.
5. **Credits extended.** Added `character_name` and `credit_order`; the key `(movieid, peopleid, credited_as)` is unchanged.
6. **Users and feedback added** for the recommender; `is_test` supports held-out evaluation.
7. **Integrity constraints added:** `UNIQUE(source, external_id)`, rating/runtime/year ranges, sentiment ∈ {−1, +1}, credited_as ∈ {A, D}, gender ∈ {M, F, ?}, one primary country per movie, and 13 foreign keys.
8. **Indexes added** for similarity/recommendation joins: year, rating/vote count, lower(title), GIN full-text, genre/country/people lookups, and GIN indexes on the `movie_features` arrays.
9. **Legacy tables retained:** `alt_titles`, `films_francais`, `forum_*`, `person_merges`. The derived `movie_title_ft_index2` table was replaced by the generated `search_vector` index.
10. **Inherited duplicates merged:** two exact duplicate FilmDB rows (`You Can Count On Me` 2000, `He's Just Not That Into You` 2009) were merged when the loader detected identical title/year/country sets.

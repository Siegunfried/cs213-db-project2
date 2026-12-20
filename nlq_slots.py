#!/usr/bin/env python3
"""Slot-filling NLQ variant for the multi-method comparison.

This is deliberately a different architecture from nlq.py: it detects the
intent from keyword sets first, extracts slots (years, runtime, genre,
country, known people), then reuses the same parameterised SQL builders.
It is still rule-based, but not order-sensitive like the regex templates.
"""
from __future__ import annotations

import re
from nlq import NLQ, PERSON_ALIASES, GENRE_ALIASES, GENRE_WORDS, COUNTRY_WORDS


class SlotNLQ(NLQ):
    def _persons(self, raw: str, low: str):
        found = []
        for cn, en in PERSON_ALIASES.items():
            pos = raw.find(cn) if cn in raw else low.find(en.lower())
            if pos >= 0 and en not in [x[0] for x in found]:
                found.append((en, pos))
        found.sort(key=lambda x: x[1])
        return [en for en, _ in found]

    def parse(self, q: str):
        raw = q.strip().strip(" .?!。？！")
        low = raw.lower()
        years = [int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", raw)]
        runtime = re.search(r"(?:longer than|over|超过|长于)\s*(\d+)", low)
        genre = None
        for cn, en in GENRE_ALIASES.items():
            if cn in raw:
                genre = en
                break
        if not genre:
            for word, en in GENRE_WORDS.items():
                if word in low:
                    genre = en
                    break
        country = self.countries(low)
        persons = self._persons(raw, low)

        # earliest / latest Chinese
        if re.search(r"(earliest|oldest|最早|最老)", low) and re.search(
                r"(chinese|china|中国|华语)", low):
            return self._earliest_chinese("ASC")
        if re.search(r"(latest|newest|最近|最新|最晚)", low) and re.search(
                r"(chinese|china|中国|华语)", low):
            return self._earliest_chinese("DESC")

        # actor in director's films
        if len(persons) >= 2 and re.search(r"(appeared|starred|acted|act\b|出演|主演|参演)", low):
            if "在" in raw and "导演" in raw:
                # Chinese: actor 在 director 导演的...
                return self._actor_in_director(persons[1], persons[0])
            # English: In which <director> films did <actor> act?
            return self._actor_in_director(persons[0], persons[1])

        # director / actor filmography
        if persons and re.search(r"(directed by|导演|执导)", low):
            return self._by_director(persons[0])
        if persons and re.search(r"(starring|with|acted by|主演|出演|参演)", low):
            return self._by_actor(persons[0])

        # grouped statistics
        if re.search(r"(how many|count|多少|几部|数量)", low) and re.search(
                r"(country|countries|国家)", low):
            return self._count_by_country()
        if re.search(r"(top|most|最多|排名)", low) and re.search(
                r"(genre|genres|类型)", low):
            return self._top_genres()

        # runtime
        if runtime:
            return self._longer_than(int(runtime.group(1)))

        # title contains
        if re.search(r"(contains|contains?|in the title|片名包含|片名有|标题包含)", low):
            m = re.search(r"['\"]([^'\"]+)['\"]", raw)
            if m:
                return self._title_contains(m.group(1))
            m = re.search(r"(?:contains|in the title|片名包含|片名有|标题包含)\s*(.+)$", raw)
            if m:
                return self._title_contains(m.group(1))

        # year range
        m = re.search(r"(?:between\s+)?(\d{4})\s*(?:and|to|到|至|-)\s*(\d{4})", low)
        if m:
            return self._year_range(int(m.group(1)), int(m.group(2)))

        # highest rated in a year
        if re.search(r"(highest[- ]rated|best|评分最高|最高分)", low) and years:
            return self._best_of_year(years[0])

        # genre + optional country / since-year
        if genre:
            min_year = None
            m = re.search(r"(?:since|after|以来|之后)\s*(\d{4})", low)
            if m:
                min_year = int(m.group(1))
            return self._by_genre(genre, country, min_year)

        # plain since
        if years and re.search(r"(since|after|以来|之后)", low):
            return self._since(years[0])

        raise ValueError("Sorry, this question is not covered by the slot templates.")

from normalization import compute_search_key


def _query_all(db, sql, params=()):
    return db.execute(sql, params).fetchall()


def _query_one(db, sql, params=()):
    return db.execute(sql, params).fetchone()


def _escape_like(value):
    """Escape SQL LIKE wildcards using ``!`` as the escape character."""
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def get_primary_form_for_sense(db, sense_id):
    """Return the primary form for a sense, or fallback to any form."""
    row = _query_one(
        db,
        """
        SELECT lf.value, lf.search_key, lf.script, lf.form_type, lf.language_id
        FROM sense s
        JOIN lemma_form lf ON lf.lemma_id = s.lemma_id
        WHERE s.id = ?
        ORDER BY lf.is_primary DESC, lf.id ASC
        LIMIT 1
        """,
        (sense_id,),
    )
    return row


def get_sense_forms(db, sense_id):
    """Return all forms for the lemma connected to a sense."""
    return _query_all(
        db,
        """
        SELECT lf.id, lf.value, lf.search_key, lf.script, lf.form_type, lf.is_primary, lf.language_id
        FROM sense s
        JOIN lemma_form lf ON lf.lemma_id = s.lemma_id
        WHERE s.id = ?
        ORDER BY lf.is_primary DESC, lf.id ASC
        """,
        (sense_id,),
    )


def get_sense_translations(
    db, source_sense_id, target_language_id=None, published_only=False
):
    """Return translated senses for a source sense.

    Args:
        source_sense_id: sense to translate from
        target_language_id: optional target language filter
        published_only: when True, only return published target lemmas
    """
    params = [source_sense_id]
    language_filter = ""
    if target_language_id is not None:
        language_filter = " AND l.language_id = ?"
        params.append(target_language_id)

    state_filter = " AND l.state = 'published'" if published_only else ""

    return _query_all(
        db,
        f"""
        SELECT
            st.target_sense_id AS sense_id,
            s.lemma_id,
            s.gloss,
            s.part_of_speech,
            l.language_id,
            st.relation_type
        FROM sense_translation st
        JOIN sense s ON s.id = st.target_sense_id
        JOIN lemma l ON l.id = s.lemma_id
        WHERE st.source_sense_id = ?{language_filter}{state_filter}
        ORDER BY st.id ASC
        """,
        tuple(params),
    )


def get_lemma_translation_links(db, lemma_id):
    """Return each sense of a lemma with its linked senses.

    Links are read in both directions and deduplicated so legacy rows that
    only have one side still appear in the admin editor.
    """
    senses = _query_all(
        db,
        """
        SELECT id AS sense_id, gloss, is_primary
        FROM sense
        WHERE lemma_id = ?
        ORDER BY is_primary DESC, id ASC
        """,
        (int(lemma_id),),
    )
    if not senses:
        return []

    sense_ids = [int(row["sense_id"]) for row in senses]
    placeholders = ",".join("?" for _ in sense_ids)
    rows = _query_all(
        db,
        f"""
        SELECT own.own_sense_id,
               own.other_sense_id,
               own.relation_type,
               other.lemma_id AS target_lemma_id,
               other_form.value AS target_word,
               language.id AS language_id,
               language.charcode AS language_code,
               language.name AS language_name,
               language.dir AS language_dir,
               target_lemma.state AS target_state
        FROM (
            SELECT source_sense_id AS own_sense_id,
                   target_sense_id AS other_sense_id,
                   relation_type
            FROM sense_translation
            WHERE source_sense_id IN ({placeholders})
            UNION
            SELECT target_sense_id AS own_sense_id,
                   source_sense_id AS other_sense_id,
                   relation_type
            FROM sense_translation
            WHERE target_sense_id IN ({placeholders})
        ) AS own
        JOIN sense other ON other.id = own.other_sense_id
        JOIN lemma target_lemma ON target_lemma.id = other.lemma_id
        JOIN lemma_form other_form
          ON other_form.lemma_id = target_lemma.id AND other_form.is_primary = 1
        JOIN languages language ON language.id = target_lemma.language_id
        WHERE own.other_sense_id != own.own_sense_id
        ORDER BY language.name ASC, other_form.value ASC
        """,
        tuple(sense_ids + sense_ids),
    )

    links_by_sense = {sense_id: [] for sense_id in sense_ids}
    seen = set()
    for row in rows:
        own_sense_id = int(row["own_sense_id"])
        other_sense_id = int(row["other_sense_id"])
        key = (own_sense_id, other_sense_id)
        if key in seen:
            continue
        seen.add(key)
        links_by_sense[own_sense_id].append(
            {
                "target_sense_id": other_sense_id,
                "target_lemma_id": int(row["target_lemma_id"]),
                "target_word": row["target_word"],
                "target_state": row["target_state"],
                "language_id": int(row["language_id"]),
                "language_code": row["language_code"],
                "language_name": row["language_name"],
                "language_dir": row["language_dir"],
                "relation_type": row["relation_type"],
            }
        )

    return [
        {
            "sense_id": int(row["sense_id"]),
            "gloss": row["gloss"],
            "is_primary": bool(row["is_primary"]),
            "links": links_by_sense[int(row["sense_id"])],
        }
        for row in senses
    ]


def find_duplicate_lemmas(db, text, language_id, exclude_lemma_id=None, limit=10):
    """Return lemmas whose primary form has the same normalized search key.

    The comparison is language-specific and uses the same search key as normal
    lookups, so English case and Hebrew nikkud do not create false negatives.
    """
    text = (text or "").strip()
    if not text or not language_id or limit < 1:
        return []

    language = _query_one(
        db, "SELECT charcode FROM languages WHERE id = ?", (int(language_id),)
    )
    if language is None:
        return []

    key = compute_search_key(text, language["charcode"])
    if not key:
        return []

    params = [int(language_id), key]
    exclude_sql = ""
    if exclude_lemma_id is not None:
        exclude_sql = " AND l.id != ?"
        params.append(int(exclude_lemma_id))
    params.append(limit)

    rows = _query_all(
        db,
        f"""
        SELECT l.id AS lemma_id,
               lf.value AS word,
               l.state,
               (SELECT s.gloss
                  FROM sense s
                 WHERE s.lemma_id = l.id AND s.is_primary = 1
                 LIMIT 1) AS gloss
        FROM lemma l
        JOIN lemma_form lf ON lf.lemma_id = l.id AND lf.is_primary = 1
        WHERE l.language_id = ?
          AND lf.search_key = ?{exclude_sql}
        ORDER BY l.id ASC
        LIMIT ?
        """,
        tuple(params),
    )
    return [dict(row) for row in rows]


def search_lemmas(db, text, language_id, limit=15):
    """Search primary forms in one language and return one row per lemma."""
    text = (text or "").strip()
    if not text or limit < 1:
        return []

    language = _query_one(
        db, "SELECT charcode FROM languages WHERE id = ?", (int(language_id),)
    )
    language_code = language["charcode"] if language is not None else ""
    key = compute_search_key(text, language_code)

    rows = _query_all(
        db,
        """
        SELECT l.id AS lemma_id,
               s.id AS sense_id,
               s.gloss,
               s.is_primary,
               lf.value AS word,
               l.state
        FROM lemma l
        JOIN lemma_form lf ON lf.lemma_id = l.id AND lf.is_primary = 1
        JOIN sense s ON s.lemma_id = l.id
        WHERE l.language_id = ?
          AND lf.search_key LIKE ? ESCAPE '!'
        ORDER BY CASE WHEN lf.search_key = ? THEN 0 ELSE 1 END,
                 lf.search_key ASC,
                 s.is_primary DESC,
                 l.id ASC
        LIMIT ?
        """,
        (
            int(language_id),
            f"%{_escape_like(key)}%",
            key,
            max(limit * 4, limit),
        ),
    )

    results = {}
    for row in rows:
        lemma_id = int(row["lemma_id"])
        current = results.get(lemma_id)
        if current is None or (
            bool(row["is_primary"]) and not current["is_primary"]
        ):
            results[lemma_id] = {
                "lemma_id": lemma_id,
                "sense_id": int(row["sense_id"]),
                "word": row["word"],
                "gloss": row["gloss"],
                "state": row["state"],
                "is_primary": bool(row["is_primary"]),
            }

    return list(results.values())[:limit]


def get_set_senses(db, word_set_id):
    """Return the senses assigned to a set with primary display form."""
    return _query_all(
        db,
        """
        SELECT
            si.sense_id,
            s.lemma_id,
            s.gloss,
            s.part_of_speech,
            l.language_id,
            l.pronunciation,
            lf.value AS wordstr,
            lf.search_key,
            lf.script
        FROM set_item si
        JOIN sense s ON s.id = si.sense_id
        JOIN lemma l ON l.id = s.lemma_id
        JOIN lemma_form lf ON lf.lemma_id = l.id
        WHERE si.word_set_id = ?
          AND lf.is_primary = 1
        ORDER BY si.id ASC
        """,
        (word_set_id,),
    )


def search_senses(db, text, language_id=None, limit=20):
    """Search senses by normalized form key."""
    if limit < 1:
        limit = 1

    lang_code = ""
    if language_id is not None:
        lang = _query_one(db, "SELECT charcode FROM languages WHERE id = ?", (language_id,))
        if lang:
            lang_code = lang["charcode"]

    key = compute_search_key(text, lang_code)
    params = [f"%{key}%"]

    language_filter = ""
    if language_id is not None:
        language_filter = " AND l.language_id = ?"
        params.append(language_id)

    params.append(limit)

    return _query_all(
        db,
        f"""
        SELECT
            s.id AS sense_id,
            s.lemma_id,
            s.gloss,
            l.language_id,
            lf.value AS primary_form,
            lf.search_key
        FROM sense s
        JOIN lemma l ON l.id = s.lemma_id
        JOIN lemma_form lf ON lf.lemma_id = l.id AND lf.is_primary = 1
        WHERE lf.search_key LIKE ?{language_filter}
        ORDER BY lf.search_key ASC
        LIMIT ?
        """,
        tuple(params),
    )

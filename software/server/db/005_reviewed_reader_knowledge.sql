-- PostgreSQL / Beside AI-01 reviewed reader knowledge.
--
-- Reviewed knowledge entries are immutable once published.  They are bound to
-- one exact existing story pack and segment id, and to the original source
-- segment text supplied by the trusted publisher from the verified manifest.
-- A quote must be an exact substring of that original text.  Entry revisions
-- always receive a new id; revoked entries are terminal and never reactivated.
--
-- Only trusted internal server-side functions publish/revoke entries.  There
-- is no public endpoint and no model call here.  Raw child questions are never
-- stored: retrieval only looks up normalized reviewed question keys.

BEGIN;

-- Same normalization as device/reader/dialogue/evidence.py:
-- NFKC, remove ASCII/fullwidth question marks, collapse all whitespace to one
-- ASCII space and trim.  No case folding or semantic normalization is applied.
CREATE FUNCTION normalize_reviewed_question(p_text text) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE
    v_text text;
BEGIN
    v_text := normalize(p_text, NFKC);
    v_text := replace(replace(v_text, '?', ''), '？', '');
    -- NFKC leaves a few Unicode whitespace/control characters that Python's
    -- str.split() treats as whitespace; fold them to ASCII space first so SQL
    -- and Python normalization agree.
    v_text := translate(
        v_text,
        chr(28) || chr(29) || chr(30) || chr(31) || chr(133) ||
        chr(5760) || chr(8232) || chr(8233),
        repeat(' ', 8)
    );
    v_text := regexp_replace(v_text, '[[:space:]]+', ' ', 'g');
    RETURN btrim(v_text);
END $$;

-- The publisher supplies the original text of a verified manifest segment.
-- The first publish for a (pack, segment) records the exact trusted source
-- text; later entries for the same segment must supply byte-for-byte identical
-- original text.  Segment bindings are immutable.
CREATE TABLE reviewed_reader_segments (
    pack_id text NOT NULL REFERENCES story_packs(id),
    segment_id text NOT NULL CHECK (btrim(segment_id) <> ''),
    source_text text NOT NULL CHECK (btrim(source_text) <> ''),
    PRIMARY KEY (pack_id, segment_id)
);

CREATE TABLE reviewed_reader_knowledge (
    id text PRIMARY KEY CHECK (btrim(id) <> ''),
    pack_id text NOT NULL,
    segment_id text NOT NULL,
    review_reference text NOT NULL CHECK (btrim(review_reference) <> ''),
    answer text NOT NULL CHECK (btrim(answer) <> ''),
    quote text NOT NULL CHECK (btrim(quote) <> ''),
    quote_start integer NOT NULL CHECK (quote_start >= 0),
    quote_end integer NOT NULL CHECK (quote_end > quote_start),
    published_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    FOREIGN KEY (pack_id, segment_id)
        REFERENCES reviewed_reader_segments(pack_id, segment_id),
    UNIQUE (id, pack_id)
    -- A scheduled entry may be cancelled (revoked) before its published_at
    -- arrives, so revoked_at is not globally constrained to be >= published_at.
    -- For entries that have already published, the update trigger still
    -- requires revoked_at >= published_at.
);

-- Only normalized reviewed question keys are stored.  Duplicate normalized
-- keys within one entry are rejected by the primary key (and pre-checked by
-- the publish function).  Multiple entries may share a key so retrieval can
-- detect conflicting reviewed answers and require clarification.
CREATE TABLE reviewed_reader_knowledge_questions (
    entry_id text NOT NULL,
    pack_id text NOT NULL,
    question_key text NOT NULL CHECK (btrim(question_key) <> ''),
    PRIMARY KEY (entry_id, question_key),
    FOREIGN KEY (entry_id, pack_id)
        REFERENCES reviewed_reader_knowledge(id, pack_id) ON DELETE RESTRICT
);

CREATE INDEX reviewed_reader_knowledge_questions_lookup
    ON reviewed_reader_knowledge_questions(pack_id, question_key);

-- Segment bindings are immutable.
CREATE FUNCTION prevent_reviewed_reader_segment_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'reviewed reader segment binding is immutable'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER reviewed_reader_segment_immutable
    BEFORE UPDATE OR DELETE ON reviewed_reader_segments
    FOR EACH ROW EXECUTE FUNCTION prevent_reviewed_reader_segment_change();

-- Validate every inserted entry against the registered original segment text,
-- even if a caller bypasses the publish function.
CREATE FUNCTION validate_reviewed_reader_knowledge() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_source text;
    v_start integer;
    v_end integer;
BEGIN
    IF NEW.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'new reviewed reader knowledge must not start revoked'
            USING ERRCODE = '23514';
    END IF;

    SELECT source_text INTO v_source
      FROM reviewed_reader_segments
     WHERE pack_id = NEW.pack_id
       AND segment_id = NEW.segment_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reviewed reader segment binding unavailable'
            USING ERRCODE = '23503';
    END IF;

    v_start := strpos(v_source, NEW.quote) - 1;
    IF v_start < 0 THEN
        RAISE EXCEPTION 'quote must be an exact substring of original segment text'
            USING ERRCODE = '23514';
    END IF;
    v_end := v_start + char_length(NEW.quote);
    IF NEW.quote_start IS DISTINCT FROM v_start
       OR NEW.quote_end IS DISTINCT FROM v_end THEN
        RAISE EXCEPTION 'quote offsets must match the exact quote in original segment text'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER reviewed_reader_knowledge_validate
    BEFORE INSERT ON reviewed_reader_knowledge
    FOR EACH ROW EXECUTE FUNCTION validate_reviewed_reader_knowledge();

-- Entry scope and content are immutable.  The only permitted change is the
-- single transition revoked_at NULL -> non-NULL.  A revoked row can never
-- change again and can never be reactivated; a revision needs a new id.
CREATE FUNCTION prevent_reviewed_reader_knowledge_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'reviewed reader knowledge is immutable and cannot be deleted'
            USING ERRCODE = '23514';
    END IF;

    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'revoked reviewed reader knowledge cannot change'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.pack_id IS DISTINCT FROM OLD.pack_id
       OR NEW.segment_id IS DISTINCT FROM OLD.segment_id
       OR NEW.review_reference IS DISTINCT FROM OLD.review_reference
       OR NEW.answer IS DISTINCT FROM OLD.answer
       OR NEW.quote IS DISTINCT FROM OLD.quote
       OR NEW.quote_start IS DISTINCT FROM OLD.quote_start
       OR NEW.quote_end IS DISTINCT FROM OLD.quote_end
       OR NEW.published_at IS DISTINCT FROM OLD.published_at THEN
        RAISE EXCEPTION 'reviewed reader knowledge identity and content are immutable'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.revoked_at IS NULL THEN
        RAISE EXCEPTION 'reviewed reader knowledge can only be revoked, not reactivated'
            USING ERRCODE = '23514';
    END IF;

    -- A scheduled entry whose published_at has not arrived yet may be revoked
    -- immediately (revoked_at < published_at).  Once published_at has arrived,
    -- revocation still cannot be backdated before published_at.
    IF OLD.published_at <= now() AND NEW.revoked_at < OLD.published_at THEN
        RAISE EXCEPTION 'published reviewed reader knowledge cannot be revoked before published_at'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER reviewed_reader_knowledge_immutable
    BEFORE UPDATE OR DELETE ON reviewed_reader_knowledge
    FOR EACH ROW EXECUTE FUNCTION prevent_reviewed_reader_knowledge_change();

-- Normalize direct question-key inserts and refuse questions for revoked or
-- missing entries.
CREATE FUNCTION prepare_reviewed_reader_question() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_revoked_at timestamptz;
BEGIN
    -- Question rows are created only by the trusted publish function for the
    -- entry it is currently publishing; a published entry cannot gain words.
    IF current_setting('beside.reviewed_publishing_entry', true)
       IS DISTINCT FROM NEW.entry_id THEN
        RAISE EXCEPTION 'reviewed reader knowledge questions can only be added by publish'
            USING ERRCODE = '23514';
    END IF;

    NEW.question_key := normalize_reviewed_question(NEW.question_key);
    IF NEW.question_key IS NULL OR NEW.question_key = '' THEN
        RAISE EXCEPTION 'reviewed question phrasing is empty after normalization'
            USING ERRCODE = '23514';
    END IF;

    SELECT revoked_at INTO v_revoked_at
      FROM reviewed_reader_knowledge
     WHERE id = NEW.entry_id
       AND pack_id = NEW.pack_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reviewed reader knowledge entry unavailable'
            USING ERRCODE = '23503';
    END IF;
    IF v_revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'revoked reviewed reader knowledge cannot change'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER reviewed_reader_question_prepare
    BEFORE INSERT ON reviewed_reader_knowledge_questions
    FOR EACH ROW EXECUTE FUNCTION prepare_reviewed_reader_question();

CREATE FUNCTION prevent_reviewed_reader_question_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'reviewed reader knowledge questions are immutable'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER reviewed_reader_question_immutable
    BEFORE UPDATE OR DELETE ON reviewed_reader_knowledge_questions
    FOR EACH ROW EXECUTE FUNCTION prevent_reviewed_reader_question_change();

-- Trusted internal publish.  The publisher supplies the exact original segment
-- text from the verified manifest, the exact quote, the approved answer, one
-- or more reviewed question phrasings, and a non-empty review reference.
CREATE FUNCTION publish_reviewed_reader_knowledge(
    p_id text,
    p_pack_id text,
    p_segment_id text,
    p_segment_text text,
    p_quote text,
    p_answer text,
    p_questions text[],
    p_review_reference text,
    p_published_at timestamptz DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
    v_registered_text text;
    v_quote_start integer;
    v_quote_end integer;
    v_question text;
    v_key text;
    v_index integer;
    v_keys text[] := ARRAY[]::text[];
    v_published_at timestamptz := COALESCE(p_published_at, now());
BEGIN
    IF p_id IS NULL OR btrim(p_id) = '' THEN
        RAISE EXCEPTION 'reviewed knowledge id is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_pack_id IS NULL OR btrim(p_pack_id) = '' THEN
        RAISE EXCEPTION 'story pack id is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_segment_id IS NULL OR btrim(p_segment_id) = '' THEN
        RAISE EXCEPTION 'segment id is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_segment_text IS NULL OR btrim(p_segment_text) = '' THEN
        RAISE EXCEPTION 'original source segment text is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_quote IS NULL OR btrim(p_quote) = '' THEN
        RAISE EXCEPTION 'reviewed quote is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_answer IS NULL OR btrim(p_answer) = '' THEN
        RAISE EXCEPTION 'approved answer is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_review_reference IS NULL OR btrim(p_review_reference) = '' THEN
        RAISE EXCEPTION 'review reference is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_questions IS NULL
       OR array_ndims(p_questions) IS DISTINCT FROM 1
       OR cardinality(p_questions) = 0 THEN
        RAISE EXCEPTION 'at least one reviewed question phrasing is required'
            USING ERRCODE = '23514';
    END IF;

    FOR v_index IN 1..cardinality(p_questions) LOOP
        v_question := p_questions[v_index];
        IF v_question IS NULL OR btrim(v_question) = '' THEN
            RAISE EXCEPTION 'reviewed question phrasing cannot be empty'
                USING ERRCODE = '23514';
        END IF;
        v_key := normalize_reviewed_question(v_question);
        IF v_key IS NULL OR v_key = '' THEN
            RAISE EXCEPTION 'reviewed question phrasing is empty after normalization'
                USING ERRCODE = '23514';
        END IF;
        IF v_key = ANY(v_keys) THEN
            RAISE EXCEPTION 'duplicate reviewed question phrasing after normalization: %', v_key
                USING ERRCODE = '23514';
        END IF;
        v_keys := array_append(v_keys, v_key);
    END LOOP;

    -- The exact pack must already exist.  Share-lock it so it cannot be
    -- removed while an entry is published.
    PERFORM 1 FROM story_packs WHERE id = p_pack_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'story pack unavailable'
            USING ERRCODE = '23503';
    END IF;

    -- Register the verified original segment text once per (pack, segment).
    -- ON CONFLICT waits for a concurrent publisher, so concurrent first
    -- publishes for the same segment converge on one binding.
    INSERT INTO reviewed_reader_segments (pack_id, segment_id, source_text)
    VALUES (p_pack_id, p_segment_id, p_segment_text)
    ON CONFLICT (pack_id, segment_id) DO NOTHING;

    SELECT source_text INTO v_registered_text
      FROM reviewed_reader_segments
     WHERE pack_id = p_pack_id
       AND segment_id = p_segment_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reviewed reader segment binding unavailable'
            USING ERRCODE = '23503';
    END IF;
    IF v_registered_text IS DISTINCT FROM p_segment_text THEN
        RAISE EXCEPTION 'original source segment text does not match trusted manifest binding'
            USING ERRCODE = '23514';
    END IF;

    v_quote_start := strpos(v_registered_text, p_quote) - 1;
    IF v_quote_start < 0 THEN
        RAISE EXCEPTION 'quote must be an exact substring of original segment text'
            USING ERRCODE = '23514';
    END IF;
    v_quote_end := v_quote_start + char_length(p_quote);

    INSERT INTO reviewed_reader_knowledge (
        id, pack_id, segment_id, review_reference, answer, quote,
        quote_start, quote_end, published_at, revoked_at
    ) VALUES (
        p_id, p_pack_id, p_segment_id, p_review_reference, p_answer, p_quote,
        v_quote_start, v_quote_end, v_published_at, NULL
    );

    PERFORM set_config('beside.reviewed_publishing_entry', p_id, true);
    FOREACH v_key IN ARRAY v_keys LOOP
        INSERT INTO reviewed_reader_knowledge_questions (
            entry_id, pack_id, question_key
        ) VALUES (
            p_id, p_pack_id, v_key
        );
    END LOOP;
    PERFORM set_config('beside.reviewed_publishing_entry', '', true);

    RETURN p_id;
END $$;

-- Trusted internal revocation.  Revoking is terminal; a second call returns
-- false and a revision must use a new id.
CREATE FUNCTION revoke_reviewed_reader_knowledge(
    p_id text,
    p_revoked_at timestamptz DEFAULT NULL
) RETURNS boolean
LANGUAGE plpgsql AS $$
DECLARE
    updated integer;
BEGIN
    IF p_id IS NULL OR btrim(p_id) = '' THEN
        RAISE EXCEPTION 'reviewed knowledge id is required'
            USING ERRCODE = '23514';
    END IF;

    UPDATE reviewed_reader_knowledge
       SET revoked_at = COALESCE(p_revoked_at, now())
     WHERE id = p_id
       AND revoked_at IS NULL;
    GET DIAGNOSTICS updated = ROW_COUNT;
    RETURN updated = 1;
END $$;

-- Deterministic retrieval scoped to one exact pack and current segment.
-- Only entries whose published_at has arrived are visible.  Current-segment
-- matches win; only if there are none are other segments of the same pack
-- considered.  Distinct answers among selected matches return
-- needs_clarification with no answer; no matches return pending.  The child
-- query is normalized only and never written to any table.
CREATE FUNCTION retrieve_reviewed_reader_knowledge(
    p_pack_id text,
    p_current_segment_id text,
    p_query text
) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE
    v_key text;
    v_matches jsonb;
    v_candidate_answers jsonb;
    v_answer_count integer;
BEGIN
    IF p_pack_id IS NULL OR btrim(p_pack_id) = '' THEN
        RAISE EXCEPTION 'story pack id is required'
            USING ERRCODE = '23514';
    END IF;
    IF p_current_segment_id IS NULL OR btrim(p_current_segment_id) = '' THEN
        RAISE EXCEPTION 'current segment id is required'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1 FROM story_packs WHERE id = p_pack_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'story pack unavailable'
            USING ERRCODE = '23503';
    END IF;

    v_key := normalize_reviewed_question(COALESCE(p_query, ''));
    IF v_key = '' THEN
        RETURN jsonb_build_object(
            'status', 'pending',
            'answer', NULL,
            'candidate_answers', jsonb_build_array(),
            'matches', jsonb_build_array()
        );
    END IF;

    SELECT jsonb_agg(to_jsonb(m) ORDER BY m.entry_id)
      INTO v_matches
      FROM (
        SELECT r.id AS entry_id,
               r.pack_id,
               r.segment_id,
               r.review_reference,
               r.answer,
               r.quote,
               r.quote_start,
               r.quote_end,
               q.question_key AS matched_question,
               true AS in_current_segment
          FROM reviewed_reader_knowledge r
          JOIN reviewed_reader_knowledge_questions q
            ON q.entry_id = r.id
           AND q.pack_id = r.pack_id
         WHERE r.pack_id = p_pack_id
           AND r.segment_id = p_current_segment_id
           AND r.revoked_at IS NULL
           AND r.published_at <= now()
           AND q.question_key = v_key
      ) m;

    IF v_matches IS NULL OR jsonb_array_length(v_matches) = 0 THEN
        SELECT jsonb_agg(to_jsonb(m) ORDER BY m.segment_id, m.entry_id)
          INTO v_matches
          FROM (
            SELECT r.id AS entry_id,
                   r.pack_id,
                   r.segment_id,
                   r.review_reference,
                   r.answer,
                   r.quote,
                   r.quote_start,
                   r.quote_end,
                   q.question_key AS matched_question,
                   false AS in_current_segment
              FROM reviewed_reader_knowledge r
              JOIN reviewed_reader_knowledge_questions q
                ON q.entry_id = r.id
               AND q.pack_id = r.pack_id
             WHERE r.pack_id = p_pack_id
               AND r.segment_id <> p_current_segment_id
               AND r.revoked_at IS NULL
               AND r.published_at <= now()
               AND q.question_key = v_key
          ) m;
    END IF;

    IF v_matches IS NULL THEN
        v_matches := jsonb_build_array();
    END IF;

    IF jsonb_array_length(v_matches) = 0 THEN
        RETURN jsonb_build_object(
            'status', 'pending',
            'answer', NULL,
            'candidate_answers', jsonb_build_array(),
            'matches', jsonb_build_array()
        );
    END IF;

    WITH elements AS (
        SELECT elem->>'answer' AS answer,
               ord
          FROM jsonb_array_elements(v_matches)
               WITH ORDINALITY AS t(elem, ord)
    ),
    distinct_answers AS (
        SELECT answer, min(ord) AS first_ord
          FROM elements
         GROUP BY answer
    )
    SELECT jsonb_agg(answer ORDER BY first_ord),
           count(*)
      INTO v_candidate_answers, v_answer_count
      FROM distinct_answers;

    IF v_answer_count > 1 THEN
        RETURN jsonb_build_object(
            'status', 'needs_clarification',
            'answer', NULL,
            'candidate_answers', v_candidate_answers,
            'matches', v_matches
        );
    END IF;

    RETURN jsonb_build_object(
        'status', 'answered',
        'answer', v_candidate_answers->>0,
        'candidate_answers', v_candidate_answers,
        'matches', v_matches
    );
END $$;

-- Convenience aliases using the shorter file/module naming.
CREATE FUNCTION publish_reviewed_knowledge(
    p_id text,
    p_pack_id text,
    p_segment_id text,
    p_segment_text text,
    p_quote text,
    p_answer text,
    p_questions text[],
    p_review_reference text,
    p_published_at timestamptz DEFAULT NULL
) RETURNS text
LANGUAGE sql AS $$
    SELECT publish_reviewed_reader_knowledge(
        p_id, p_pack_id, p_segment_id, p_segment_text, p_quote,
        p_answer, p_questions, p_review_reference, p_published_at
    )
$$;

CREATE FUNCTION revoke_reviewed_knowledge(
    p_id text,
    p_revoked_at timestamptz DEFAULT NULL
) RETURNS boolean
LANGUAGE sql AS $$
    SELECT revoke_reviewed_reader_knowledge(p_id, p_revoked_at)
$$;

CREATE FUNCTION retrieve_reviewed_knowledge(
    p_pack_id text,
    p_current_segment_id text,
    p_query text
) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT retrieve_reviewed_reader_knowledge(
        p_pack_id, p_current_segment_id, p_query
    )
$$;

COMMIT;

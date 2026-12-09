-- Evidence-based spare fitting conclusions.
--
-- A spare is no longer passed on a size allowance plus a bare vote.  Each rank
-- row carries the three-way decision learned from this troupe's own trials:
--   eligible   - hard conditions hold and close accepted wear evidence exists
--   edge       - hard conditions hold but no close accepted wear record; held
--                for a real witnessed fitting
--   ineligible - a hard condition fails
-- fit_eligible stays the boolean projection of decision='eligible' so the
-- existing handoff foreign keys and reads keep working.  gower_distance stores
-- the nearest-neighbour distance and nearest_accepted_ref / accepted_neighbors
-- record the concrete wear evidence behind the conclusion.
ALTER TABLE backup_ranks
    ADD COLUMN decision text NOT NULL
        DEFAULT 'edge'
        CHECK (decision IN ('eligible', 'edge', 'ineligible')),
    ADD COLUMN nearest_accepted_ref text,
    ADD COLUMN accepted_neighbors integer NOT NULL DEFAULT 0
        CHECK (accepted_neighbors >= 0);

UPDATE backup_ranks
SET decision = CASE WHEN fit_eligible THEN 'eligible' ELSE 'ineligible' END;

-- Edge spares wait for an actual fitting.  A witnessed fitting records the
-- real wear result and, when passed, promotes an edge row to eligible without
-- creating a second candidate.
ALTER TABLE performer_witnesses
    ADD COLUMN fitting_passed boolean NOT NULL DEFAULT true,
    ADD COLUMN evidence_basis text NOT NULL DEFAULT 'rank';

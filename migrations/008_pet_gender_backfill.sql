-- Replace legacy pet gender values with a valid male/female value.
--
-- Deterministic order:
--   1. Keep existing male/female values (case-normalized).
--   2. Use pet_types.default_gender when it is male or female.
--   3. Otherwise assign even pet IDs female and odd pet IDs male.
--
-- Run scripts/migrate_pet_gender.py to apply the same rule and print a report
-- of every changed pet.

PRAGMA foreign_keys = OFF;
BEGIN TRANSACTION;

UPDATE pets
SET gender = CASE
    WHEN lower(coalesce(gender, '')) IN ('male', 'female') THEN lower(gender)
    WHEN (
        SELECT lower(default_gender)
        FROM pet_types
        WHERE pet_types.id = pets.type
    ) IN ('male', 'female') THEN (
        SELECT lower(default_gender)
        FROM pet_types
        WHERE pet_types.id = pets.type
    )
    WHEN pets.id % 2 = 0 THEN 'female'
    ELSE 'male'
END
WHERE lower(coalesce(gender, '')) NOT IN ('male', 'female');

COMMIT;
PRAGMA foreign_keys = ON;

-- Who the person is (sign-up form): name, date of birth, occupation, optional details.
-- 1:1 with users, in its own table on purpose:
--   * users is read on every authenticated request (auth + plan, cached in Redis) — personal data stays out of
--     that hot path and out of the cache;
--   * accounts without a person (service / system accounts) simply have no row;
--   * erased with the account (ON DELETE CASCADE), included in "Download my data".
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id            CHAR(36)     NOT NULL,
    first_name         VARCHAR(60)  NOT NULL,
    last_name          VARCHAR(60)  NOT NULL,
    date_of_birth      DATE         NOT NULL,
    occupation         VARCHAR(32)  NOT NULL,                 -- student | software_it | engineering | business_finance | healthcare | education | other
    occupation_other   VARCHAR(80)  NULL,                     -- only when occupation = other
    organization       VARCHAR(120) NULL,                     -- company or school (optional)
    country            CHAR(2)      NULL,                     -- ISO 3166-1 alpha-2 (optional)
    use_cases          JSON         NULL,                     -- ["ev", "shopping", "finance", "other"] (optional)
    referral           VARCHAR(32)  NULL,                     -- how they heard of us (optional)
    terms_accepted_at  DATETIME(6)  NOT NULL,
    created_at         DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at         DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (user_id),
    KEY idx_user_profiles_occupation (occupation),            -- Admin: who signs up (students vs …)
    CONSTRAINT fk_user_profiles_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

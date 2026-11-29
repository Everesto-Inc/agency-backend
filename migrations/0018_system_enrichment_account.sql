-- The account background jobs bill their model calls to (data enrichment). It cannot log in:
-- inactive, and '!' is not a valid password hash. Its costs show up in Admin → Usage under its own email.
INSERT IGNORE INTO users (id, email, hashed_password, role, plan, is_active)
VALUES ('00000000-0000-4000-8000-00000000e001', 'enrichment@system.agency.internal', '!', 'service', 'internal', FALSE);

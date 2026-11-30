-- Per-account daily question limit (Admin → Users). NULL = the default from config/plans.yaml (default_daily_questions).
ALTER TABLE users ADD COLUMN daily_question_limit INT NULL AFTER is_active;

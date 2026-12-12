-- Card Content Checker: database tables (MySQL 8 on AWS RDS).
-- You already ran this in DBeaver. Kept here as a record, and for setting up
-- a fresh database later. Safe to run again (IF NOT EXISTS).

CREATE DATABASE IF NOT EXISTS card_content_checker
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS card_content_checker.users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  full_name VARCHAR(100) NOT NULL DEFAULT '',
  role ENUM('admin', 'operator') NOT NULL DEFAULT 'operator',
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS card_content_checker.jobs (
  id INT AUTO_INCREMENT PRIMARY KEY,
  order_no VARCHAR(50) NOT NULL,
  customer_name VARCHAR(150) NOT NULL,
  notes TEXT NULL,
  status ENUM('pending', 'in_progress', 'approved') NOT NULL DEFAULT 'pending',
  assigned_to INT NOT NULL,
  created_by INT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  approved_at DATETIME NULL,
  approved_by INT NULL,
  approved_with_corrections BOOLEAN NOT NULL DEFAULT FALSE,  -- approved with accepted corrections
  CONSTRAINT fk_jobs_approver FOREIGN KEY (approved_by) REFERENCES card_content_checker.users (id),
  CONSTRAINT fk_jobs_assigned FOREIGN KEY (assigned_to) REFERENCES card_content_checker.users (id),
  CONSTRAINT fk_jobs_creator FOREIGN KEY (created_by) REFERENCES card_content_checker.users (id),
  INDEX idx_jobs_assigned_status (assigned_to, status),
  INDEX idx_jobs_status_created (status, created_at),
  INDEX idx_jobs_created (created_at),                     -- job list, newest first
  INDEX idx_jobs_assigned_created (assigned_to, created_at), -- an operator's job list
  INDEX idx_jobs_updated (updated_at),                     -- job list "last worked on" filter
  INDEX idx_jobs_approved (approved_at)                    -- dashboard: approved in the period
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS card_content_checker.checks (
  id INT AUTO_INCREMENT PRIMARY KEY,
  job_id INT NOT NULL,
  user_id INT NOT NULL,
  file_name VARCHAR(255) NOT NULL,
  image_key VARCHAR(500) NOT NULL,
  image_width INT NULL,   -- card size in pixels, as the browser shows it
  image_height INT NULL,
  corrected_image_key VARCHAR(500) NULL,  -- the card with accepted corrections applied (PNG)
  corrected_by INT NULL,
  corrected_at DATETIME NULL,
  corrected_render_version INT NULL,  -- the frontend renderer version that drew the corrected image
  languages JSON NOT NULL,
  ocr_confidence FLOAT NOT NULL,
  text_lines JSON NOT NULL,
  issues JSON NOT NULL,
  ignored_ids JSON NOT NULL,
  ignore_log JSON NULL,  -- who ignored/unignored which issues, when, and why
  accepted_ids JSON NULL,  -- issues fixed by applying the AI's suggestion (never also ignored)
  accept_log JSON NULL,    -- who accepted/unaccepted which issues, when, and why
  model_used VARCHAR(100) NULL,  -- AI model that answered ("sample" in sample mode)
  used_fallback BOOLEAN NULL,    -- TRUE = the main model failed and a backup answered
  input_tokens INT NULL,
  output_tokens INT NULL,        -- includes the model's thinking tokens (billed as output)
  duration_ms INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_checks_job FOREIGN KEY (job_id) REFERENCES card_content_checker.jobs (id) ON DELETE CASCADE,
  CONSTRAINT fk_checks_user FOREIGN KEY (user_id) REFERENCES card_content_checker.users (id),
  CONSTRAINT fk_checks_corrected_by FOREIGN KEY (corrected_by) REFERENCES card_content_checker.users (id),
  INDEX idx_checks_job_created (job_id, created_at),
  INDEX idx_checks_created (created_at)
) ENGINE = InnoDB;

-- One row per check that didn't finish, so failures can be counted by reason.
CREATE TABLE IF NOT EXISTS card_content_checker.check_failures (
  id INT AUTO_INCREMENT PRIMARY KEY,
  job_id INT NOT NULL,
  user_id INT NOT NULL,
  reason VARCHAR(30) NOT NULL,   -- credits, key, model, busy, timeout, bad_answer, server_error, ...
  message VARCHAR(500) NOT NULL DEFAULT '',
  model_used VARCHAR(100) NULL,
  input_tokens INT NULL,
  output_tokens INT NULL,
  duration_ms INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_failures_job FOREIGN KEY (job_id) REFERENCES card_content_checker.jobs (id) ON DELETE CASCADE,
  CONSTRAINT fk_failures_user FOREIGN KEY (user_id) REFERENCES card_content_checker.users (id),
  INDEX idx_failures_created (created_at),
  INDEX idx_failures_job (job_id)
) ENGINE = InnoDB;

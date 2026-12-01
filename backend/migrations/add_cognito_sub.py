import os
import sqlite3
import logging
from sqlalchemy import inspect, text
from app.db import engine, Base
from app.models import User, AccountLinkChallenge, AccountLinkAudit

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("migration")


def run_migration():
    logger.info("Starting standalone migration: add cognito_sub and account linking tables")

    database_url = engine.url.render_as_string(hide_password=False)

    # 1. Consistent Backup if SQLite
    if database_url.startswith("sqlite"):
        db_path = database_url.replace("sqlite:///", "").replace("sqlite://", "")
        if db_path and os.path.exists(db_path):
            backup_path = f"{db_path}.bak"
            logger.info(f"Performing online SQLite backup to {backup_path}")
            src = sqlite3.connect(db_path)
            dst = sqlite3.connect(backup_path)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
            logger.info("SQLite backup completed successfully")

    # 2. Inspect existing schema and add columns/tables
    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()

    with engine.begin() as conn:
        # Check users table columns
        user_columns = [col["name"] for col in inspector.get_columns("users")]
        if "cognito_sub" not in user_columns:
            logger.info("Adding 'cognito_sub' column to 'users' table")
            conn.execute(text("ALTER TABLE users ADD COLUMN cognito_sub VARCHAR;"))
        else:
            logger.info("'cognito_sub' column already exists in 'users' table")

        # Pre-execution duplicate check before creating unique index
        logger.info("Running pre-execution duplicate check on cognito_sub")
        result = conn.execute(text("SELECT cognito_sub, COUNT(*) FROM users WHERE cognito_sub IS NOT NULL GROUP BY cognito_sub HAVING COUNT(*) > 1;")).fetchall()
        if result:
            raise ValueError(f"Migration aborted: Duplicate cognito_sub values found: {result}")

        # Create unique index on cognito_sub if not present
        existing_indexes = [idx["name"] for idx in inspector.get_indexes("users")]
        if "ix_users_cognito_sub" not in existing_indexes:
            logger.info("Creating unique index 'ix_users_cognito_sub'")
            conn.execute(text("CREATE UNIQUE INDEX ix_users_cognito_sub ON users(cognito_sub);"))
        else:
            logger.info("Unique index 'ix_users_cognito_sub' already exists")

    # 3. Create challenge and audit tables idempotently via SQLAlchemy Base metadata
    logger.info("Creating AccountLinkChallenge and AccountLinkAudit tables if not present")
    Base.metadata.create_all(bind=engine)

    # 4. Post-execution verification
    inspector = inspect(engine)
    updated_user_cols = [col["name"] for col in inspector.get_columns("users")]
    updated_tables = inspector.get_table_names()

    assert "cognito_sub" in updated_user_cols, "Verification failed: cognito_sub column missing"
    assert "account_link_challenges" in updated_tables, "Verification failed: account_link_challenges table missing"
    assert "account_link_audits" in updated_tables, "Verification failed: account_link_audits table missing"

    logger.info("Migration completed and verified successfully!")


if __name__ == "__main__":
    run_migration()

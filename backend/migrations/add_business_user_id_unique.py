import logging
from sqlalchemy import inspect, text
from app.db import engine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("migration")


def run_migration():
    logger.info("Starting standalone migration: update businesses table schema and unique user_id constraint")

    inspector = inspect(engine)
    tables = inspector.get_table_names()

    if "businesses" not in tables:
        logger.info("Businesses table does not exist yet. Metadata create_all will handle creation.")
        return

    with engine.begin() as conn:
        # 1. Add missing columns idempotently
        existing_cols = [col["name"] for col in inspector.get_columns("businesses")]
        new_cols = [
            ("city", "VARCHAR"),
            ("whatsapp", "VARCHAR"),
            ("brand_personality", "VARCHAR"),
            ("tone_of_voice", "VARCHAR"),
            ("target_audience", "VARCHAR"),
            ("preferred_cta", "VARCHAR"),
            ("social_handles", "JSON"),
        ]
        for col_name, col_type in new_cols:
            if col_name not in existing_cols:
                logger.info(f"Adding '{col_name}' column ({col_type}) to 'businesses' table...")
                conn.execute(text(f"ALTER TABLE businesses ADD COLUMN {col_name} {col_type};"))
            else:
                logger.info(f"Column '{col_name}' already exists in 'businesses' table.")

        # 2. Check for duplicates before creating unique index
        logger.info("Checking for existing duplicate user_id records in businesses table...")
        duplicates = conn.execute(
            text("SELECT user_id, COUNT(*) FROM businesses GROUP BY user_id HAVING COUNT(*) > 1;")
        ).fetchall()

        if duplicates:
            raise ValueError(
                f"Migration aborted: Found user_id values with multiple businesses: {duplicates}. "
                "Resolve duplicate business profiles before applying unique index."
            )

        # 3. Create unique index idempotently
        existing_indexes = [idx["name"] for idx in inspector.get_indexes("businesses")]
        if "ix_businesses_user_id" not in existing_indexes:
            logger.info("Creating unique index 'ix_businesses_user_id' on businesses(user_id)...")
            conn.execute(text("CREATE UNIQUE INDEX ix_businesses_user_id ON businesses(user_id);"))
            logger.info("Unique index 'ix_businesses_user_id' created successfully.")
        else:
            logger.info("Unique index 'ix_businesses_user_id' already exists.")

    logger.info("Migration completed successfully!")


if __name__ == "__main__":
    run_migration()

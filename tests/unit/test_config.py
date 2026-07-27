from fitatlas.config import Settings


def test_alembic_database_url_escapes_percent_for_config_parser() -> None:
    settings = Settings(database_url="postgresql+asyncpg://fitatlas:p%40ss@db:5432/fitatlas")

    assert settings.alembic_database_url == (
        "postgresql+asyncpg://fitatlas:p%%40ss@db:5432/fitatlas"
    )

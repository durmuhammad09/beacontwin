from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from database.models import Base
from database.session import DATABASE_URL


config = context.config

if config.config_file_name is not None:
    # Keep loggers that already exist (the API's, when migrations run in-process): the default would disable them.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# Tests point Alembic at a disposable database via config.attributes;
# everything else uses DATABASE_URL from the environment / .env.
URL = config.attributes.get("database_url") or DATABASE_URL


def include_object(obj, name, type_, reflected, compare_to):
    # Leave tables this app does not own (e.g. legacy v1 tables) alone.
    if type_ == "table" and reflected and compare_to is None:
        return False

    return True


def run_migrations_offline() -> None:
    context.configure(
        url=URL,
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(URL, hide_parameters=True)

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

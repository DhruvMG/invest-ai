from sqlalchemy import Engine, text


def test_connects_to_postgres_17(test_engine: Engine) -> None:
    with test_engine.connect() as conn:
        version_num = conn.execute(text("SHOW server_version_num")).scalar_one()
    assert int(version_num) // 10000 == 17

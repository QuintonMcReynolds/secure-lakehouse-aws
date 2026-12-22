import os

import pytest

# Fake credentials, so a test can never reach a real AWS account.
os.environ.update(
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_SESSION_TOKEN="testing",
    AWS_DEFAULT_REGION="us-east-1",
)


@pytest.fixture(scope="session")
def spark(tmp_path_factory):
    from lakehouse.pipeline import local_spark

    os.chdir(tmp_path_factory.mktemp("spark"))
    session = local_spark()
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()

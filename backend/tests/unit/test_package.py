import re

import reinly_server


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", reinly_server.__version__)

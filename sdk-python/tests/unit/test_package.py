import re

import reinly


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", reinly.__version__)

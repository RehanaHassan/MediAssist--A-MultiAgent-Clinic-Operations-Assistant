import re

from mediassist.config import REPO_ROOT, Settings


def test_env_example_documents_every_setting():
    documented = set(re.findall(r"^([A-Z0-9_]+)=", (REPO_ROOT / ".env.example").read_text(), re.M))
    required = {name.upper() for name in Settings.model_fields}

    assert required - documented == set()


def test_relative_paths_resolve_from_repo_root():
    settings = Settings(_env_file=None, database_path="data/x.db")

    assert settings.database_path == REPO_ROOT / "data" / "x.db"

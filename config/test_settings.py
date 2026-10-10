"""Isolated PostgreSQL restore target for the Docker verification protocol."""
from .settings import *

if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    _configured_names = {db["NAME"] for db in DATABASES.values()}
    _default_test = "test_" + DATABASES["default"]["NAME"]
    while _default_test in _configured_names:
        _default_test += "_isolated"
    _restore_test = _default_test + "_restore_target"
    while _restore_test in _configured_names:
        _restore_test += "_isolated"
    DATABASES["default"]["TEST"] = {"NAME": _default_test}
    DATABASES["restore"] = {**DATABASES["default"], "NAME": "masterdata_restore_test_target",
                            "TEST": {"NAME": _restore_test}}

from django.db.backends.postgresql.base import DatabaseWrapper
from django.test import SimpleTestCase

from nepse_lab.settings import database_config_from_url, default_database_config


class NeonSettingsTests(SimpleTestCase):
    def test_database_url_parsed_with_ssl(self):
        config = default_database_config({
            "DATABASE_URL": (
                "postgresql://user:p%40ss@ep-example.neon.tech:5432/"
                "nepse?sslmode=require"
            )
        })
        self.assertEqual(config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(config["NAME"], "nepse")
        self.assertEqual(config["USER"], "user")
        self.assertEqual(config["PASSWORD"], "p@ss")
        self.assertEqual(config["HOST"], "ep-example.neon.tech")
        self.assertEqual(config["OPTIONS"]["sslmode"], "require")
        self.assertEqual(config["CONN_MAX_AGE"], 0)
        self.assertTrue(config["DISABLE_SERVER_SIDE_CURSORS"])

    def test_postgres_url_fallback_and_remote_ssl_default(self):
        config = default_database_config({
            "POSTGRES_URL": "postgres://u:p@ep-x.neon.tech/db"
        })
        self.assertEqual(config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(config["OPTIONS"]["sslmode"], "require")

    def test_sqlite_fallback_local(self):
        config = default_database_config({})
        self.assertEqual(config["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(config["NAME"].name, "db.sqlite3")

    def test_non_postgres_url_rejected(self):
        with self.assertRaises(ValueError):
            database_config_from_url("mysql://u:p@host/db")

    def test_config_complete_for_dynamic_target_connection(self):
        # transfer_to_neon registers this dict at runtime, bypassing
        # ConnectionHandler.configure_settings() defaults. It must
        # therefore be complete enough for migrate on the target.
        config = database_config_from_url(
            "postgresql://u:p@ep-x.neon.tech/db?sslmode=require"
        )
        self.assertFalse(config["ATOMIC_REQUESTS"])
        self.assertTrue(config["AUTOCOMMIT"])
        self.assertFalse(config["CONN_HEALTH_CHECKS"])
        self.assertIsNone(config["TIME_ZONE"])
        self.assertEqual(
            config["TEST"],
            {
                "CHARSET": None,
                "COLLATION": None,
                "MIGRATE": True,
                "MIRROR": None,
                "NAME": None,
            },
        )
        # Regression: this raised KeyError: 'TIME_ZONE' during
        # transfer_to_neon --migrate. check_settings() must pass
        # without opening a network connection.
        wrapper = DatabaseWrapper(config, alias="target")
        wrapper.check_settings()

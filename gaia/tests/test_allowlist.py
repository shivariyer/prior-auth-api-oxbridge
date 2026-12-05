"""The allowlist matches the database grants in db/migrations/001_schema.sql."""

import unittest

from gaia.allowlist import (
    APOLLO,
    MILO,
    AllowlistError,
    ColumnType,
    columns,
    delete_table,
    primary_key,
    read_columns,
    tables,
    update_table,
    write_columns,
)


def names(service: str, table: str, *, write: bool = False) -> tuple[str, ...]:
    source = write_columns(service, table) if write else read_columns(service, table)
    return tuple(column.name for column in source)


class AllowlistTest(unittest.TestCase):
    def test_apollo_writes_accounts_and_coverage(self) -> None:
        self.assertEqual(names(APOLLO, "users", write=True), names(APOLLO, "users"))
        self.assertIn("token_hash", names(APOLLO, "users"))
        self.assertIn("token_expires_at", names(APOLLO, "users"))
        self.assertIn("session_revoked_at", names(APOLLO, "users"))
        self.assertIn("disabled_at", names(APOLLO, "users", write=True))
        self.assertEqual(
            names(APOLLO, "permissions", write=True),
            ("user_type", "permissions"),
        )
        self.assertEqual(
            names(APOLLO, "patients", write=True),
            ("doctor_id", "patient_ids"),
        )
        self.assertEqual(
            names(APOLLO, "patient_health_coverage", write=True),
            (
                "coverage_id",
                "patient_id",
                "health_plan_name",
                "health_plan_id",
                "coverage_start",
                "coverage_end",
                "coverage_rules",
                "is_primary",
            ),
        )
        delete_table(APOLLO, "patient_health_coverage")
        with self.assertRaises(AllowlistError):
            delete_table(MILO, "patient_health_coverage")

    def test_apollo_cannot_use_authorization_tables(self) -> None:
        for table in ("requests", "request_workflows"):
            with self.assertRaises(AllowlistError):
                read_columns(APOLLO, table)

    def test_milo_reads_coverage_patients_and_non_secret_account_columns(self) -> None:
        self.assertEqual(
            names(MILO, "users"),
            (
                "id",
                "name",
                "email",
                "user_type",
                "practice_name",
                "timezone",
                "created_at",
            ),
        )
        for secret in ("token_hash", "token_expires_at", "session_revoked_at", "disabled_at"):
            with self.assertRaises(AllowlistError):
                columns(MILO, "users", [secret])
        self.assertEqual(names(MILO, "patients")[0], "doctor_id")
        self.assertIn("health_plan_name", names(MILO, "patient_health_coverage"))
        with self.assertRaises(AllowlistError):
            write_columns(MILO, "patients")
        with self.assertRaises(AllowlistError):
            write_columns(MILO, "users")

    def test_milo_writes_requests_and_workflows(self) -> None:
        self.assertIn("procedures", names(MILO, "requests", write=True))
        self.assertIn("version", names(MILO, "requests", write=True))
        self.assertIn("request_record", names(MILO, "request_workflows", write=True))
        self.assertEqual(names(MILO, "requests"), names(MILO, "requests", write=True))
        self.assertEqual(
            names(MILO, "request_workflows"),
            names(MILO, "request_workflows", write=True),
        )
        update_table(MILO, "requests")
        with self.assertRaises(AllowlistError):
            update_table(MILO, "request_workflows")

    def test_milo_cannot_read_the_permissions_table(self) -> None:
        with self.assertRaises(AllowlistError):
            read_columns(MILO, "permissions")
        self.assertEqual(
            tables(MILO),
            ("users", "patient_health_coverage", "patients", "requests", "request_workflows"),
        )
        self.assertEqual(
            tables(APOLLO),
            ("permissions", "users", "patient_health_coverage", "patients"),
        )

    def test_column_types_and_primary_keys(self) -> None:
        email = columns(APOLLO, "users", ["email"])[0]
        self.assertEqual(email.type, ColumnType.CITEXT)
        procedures = columns(MILO, "requests", ["procedures"])[0]
        self.assertEqual(procedures.type, ColumnType.JSONB)
        permissions = columns(APOLLO, "permissions", ["permissions"])[0]
        self.assertEqual(permissions.type, ColumnType.TEXT_ARRAY)
        patient_ids = columns(MILO, "patients", ["patient_ids"])[0]
        self.assertEqual(patient_ids.type, ColumnType.UUID_ARRAY)

        version = columns(MILO, "requests", ["version"])[0]
        self.assertEqual(version.type, ColumnType.INTEGER)
        self.assertEqual(primary_key(APOLLO, "users"), ("id",))
        self.assertEqual(primary_key(APOLLO, "permissions"), ("user_type",))
        self.assertEqual(primary_key(MILO, "patients"), ("doctor_id",))
        self.assertEqual(primary_key(MILO, "requests"), ("id",))
        self.assertEqual(primary_key(MILO, "request_workflows"), ("snapshot_id",))

    def test_requested_order_is_preserved_and_unknown_names_are_refused(self) -> None:
        resolved = columns(MILO, "requests", ["approval_status", "id"])
        self.assertEqual(tuple(column.name for column in resolved), ("approval_status", "id"))

        with self.assertRaises(AllowlistError):
            columns(MILO, "requests", [])
        with self.assertRaises(AllowlistError):
            columns(MILO, "requests", ["id", "id"])
        with self.assertRaises(AllowlistError):
            columns(MILO, "requests", ["not_a_column"])
        with self.assertRaises(AllowlistError):
            read_columns(MILO, "not_a_table")
        with self.assertRaises(AllowlistError):
            read_columns("propylon", "users")


if __name__ == "__main__":
    unittest.main()

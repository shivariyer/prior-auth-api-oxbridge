"""Statements quote allowlisted names and bind every value."""

import unittest

from gaia.allowlist import MILO, AllowlistError
from gaia.sql import QueryError, build_delete, build_insert, build_select, build_update


class SelectTest(unittest.TestCase):
    def test_pending_requests_example(self) -> None:
        statement = build_select(
            MILO,
            {
                "table": "requests",
                "columns": ["id", "approval_status", "patient_id"],
                "filters": [{"column": "approval_status", "op": "eq", "value": "pending"}],
                "order_by": [{"column": "created_at", "dir": "asc"}],
                "limit": 50,
                "offset": 0,
            },
        )
        self.assertEqual(
            statement.sql,
            'SELECT "id", "approval_status", "patient_id" '
            'FROM "app"."requests" '
            'WHERE "approval_status" = %s::text '
            'ORDER BY "created_at" ASC '
            "LIMIT %s OFFSET %s",
        )
        self.assertEqual(statement.params, ("pending", 50, 0))
        self.assertIsNone(statement.require_count)

    def test_filter_value_is_not_written_into_the_sql(self) -> None:
        hostile = "pending' OR '1'='1"
        statement = build_select(
            MILO,
            {
                "table": "requests",
                "columns": ["id"],
                "filters": [{"column": "approval_status", "op": "eq", "value": hostile}],
                "limit": 1,
            },
        )
        self.assertNotIn(hostile, statement.sql)
        self.assertEqual(statement.params[0], hostile)
        self.assertIn("OFFSET %s", statement.sql)
        self.assertEqual(statement.params[-1], 0)

    def test_in_and_null_filters(self) -> None:
        statement = build_select(
            MILO,
            {
                "table": "requests",
                "columns": ["id"],
                "filters": [
                    {"column": "approval_status", "op": "in", "value": ["pending", "expired"]},
                    {"column": "last_reviewed_by", "op": "is_null"},
                    {"column": "date_of_service", "op": "lte", "value": "2026-12-01"},
                ],
                "limit": 10,
            },
        )
        self.assertIn('"approval_status" = ANY(%s::text[])', statement.sql)
        self.assertIn('"last_reviewed_by" IS NULL', statement.sql)
        self.assertIn('"date_of_service" <= %s::date', statement.sql)
        self.assertEqual(statement.params[0], ["pending", "expired"])
        self.assertEqual(statement.params[1], "2026-12-01")

    def test_limit_offset_and_operator_are_checked(self) -> None:
        base = {"table": "requests", "columns": ["id"]}
        with self.assertRaises(QueryError):
            build_select(MILO, base)
        with self.assertRaises(QueryError):
            build_select(MILO, {**base, "limit": 501})
        with self.assertRaises(QueryError):
            build_select(MILO, {**base, "limit": True})
        with self.assertRaises(QueryError):
            build_select(MILO, {**base, "limit": 1, "order_by": [{"column": "id", "dir": "up"}]})
        with self.assertRaises(QueryError):
            build_select(
                MILO,
                {**base, "limit": 1, "filters": [{"column": "id", "op": "is_null", "value": "x"}]},
            )
        with self.assertRaises(QueryError):
            build_select(
                MILO,
                {**base, "limit": 1, "filters": [{"column": "id", "op": "eq", "value": None}]},
            )
        with self.assertRaises(QueryError):
            build_select(
                MILO,
                {**base, "limit": 1, "filters": [{"column": "id", "op": "in", "value": [None]}]},
            )

    def test_milo_cannot_select_a_session_column_or_another_services_table(self) -> None:
        with self.assertRaises(AllowlistError):
            build_select(MILO, {"table": "users", "columns": ["token_hash"], "limit": 1})
        with self.assertRaises(AllowlistError):
            build_select("apollo", {"table": "requests", "columns": ["id"], "limit": 1})


class InsertTest(unittest.TestCase):
    def test_insert_returns_every_column_and_binds_values(self) -> None:
        statement = build_insert(
            "apollo",
            {
                "table": "permissions",
                "rows": [
                    {"permissions": ["view_all"], "user_type": "auditor"},
                    {"user_type": "member", "permissions": ["view_own_requests"]},
                ],
            },
        )
        self.assertEqual(
            statement.sql,
            'INSERT INTO "app"."permissions" ("user_type", "permissions") '
            "VALUES (%s::text, %s::text[]), (%s::text, %s::text[]) "
            'RETURNING "user_type", "permissions"',
        )
        self.assertEqual(
            statement.params,
            ("auditor", ["view_all"], "member", ["view_own_requests"]),
        )

    def test_a_hostile_value_stays_in_the_parameters(self) -> None:
        hostile = ["view_all'; drop table app.requests"]
        statement = build_insert(
            "apollo",
            {"table": "permissions", "rows": [{"user_type": "auditor", "permissions": hostile}]},
        )
        self.assertNotIn("drop table", statement.sql)
        self.assertEqual(statement.params[1], hostile)

    def test_rows_must_agree_and_name_writable_columns(self) -> None:
        with self.assertRaises(QueryError):
            build_insert("apollo", {"table": "permissions", "rows": []})
        with self.assertRaises(QueryError):
            build_insert(
                "apollo",
                {
                    "table": "permissions",
                    "rows": [
                        {"user_type": "auditor"},
                        {"user_type": "member", "permissions": ["view_own_requests"]},
                    ],
                },
            )
        with self.assertRaises(AllowlistError):
            build_insert(MILO, {"table": "users", "rows": [{"email": "a@example.com"}]})


class UpdateTest(unittest.TestCase):
    def test_pickup_sets_the_assignee_only_when_one_row_matches(self) -> None:
        statement = build_update(
            MILO,
            {
                "table": "requests",
                "filters": [
                    {"column": "id", "op": "eq", "value": "9c0d1e2f-3333-4444-8555-666677778888"},
                    {"column": "approval_status", "op": "eq", "value": "pending"},
                    {"column": "assigned_to", "op": "is_null"},
                    {"column": "version", "op": "eq", "value": 1},
                ],
                "set": {
                    "assigned_at": "2026-11-25T18:10:00Z",
                    "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
                    "version": 2,
                },
                "require_count": 1,
            },
        )
        self.assertEqual(
            statement.sql,
            'UPDATE "app"."requests" '
            'SET "assigned_to" = %s::uuid, "assigned_at" = %s::timestamptz, "version" = %s::integer '
            'WHERE "id" = %s::uuid AND "approval_status" = %s::text AND "assigned_to" IS NULL AND "version" = %s::integer',
        )
        self.assertEqual(
            statement.params,
            (
                "2b3c4d5e-6666-4777-8888-999900001111",
                "2026-11-25T18:10:00Z",
                2,
                "9c0d1e2f-3333-4444-8555-666677778888",
                "pending",
                1,
            ),
        )
        self.assertEqual(statement.require_count, 1)

    def test_append_only_and_identity_columns_are_refused(self) -> None:
        with self.assertRaises(AllowlistError):
            build_update(
                MILO,
                {
                    "table": "request_workflows",
                    "filters": [{"column": "request_id", "op": "eq", "value": "req"}],
                    "set": {"editor_notes": "tampered"},
                },
            )
        with self.assertRaises(QueryError):
            build_update(
                MILO,
                {
                    "table": "requests",
                    "filters": [{"column": "id", "op": "eq", "value": "req"}],
                    "set": {"id": "other"},
                },
            )
        with self.assertRaises(QueryError):
            build_update(
                MILO,
                {
                    "table": "requests",
                    "filters": [{"column": "id", "op": "eq", "value": "req"}],
                    "set": {"created_at": "2026-11-25T18:00:00Z"},
                },
            )

    def test_an_update_without_filters_is_refused(self) -> None:
        with self.assertRaises(QueryError):
            build_update(MILO, {"table": "requests", "filters": [], "set": {"diagnosis": "M54.5"}})
        with self.assertRaises(AllowlistError):
            build_update("apollo", {"table": "requests", "filters": [{"column": "id", "op": "eq", "value": "x"}], "set": {"diagnosis": "M54.5"}})


class DeleteTest(unittest.TestCase):
    def test_apollo_deletes_one_patient_list_by_filter(self) -> None:
        statement = build_delete(
            "apollo",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": "8d7c6b5a-4444-4555-8666-777788889999"}],
                "require_count": 1,
            },
        )
        self.assertEqual(
            statement.sql,
            'DELETE FROM "app"."patients" WHERE "doctor_id" = %s::uuid',
        )
        self.assertEqual(statement.params, ("8d7c6b5a-4444-4555-8666-777788889999",))
        self.assertEqual(statement.require_count, 1)

    def test_apollo_deletes_one_account_by_filter(self) -> None:
        statement = build_delete(
            "apollo",
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": "4d5e6f70-8888-4999-8aaa-111122223333"}],
                "require_count": 1,
            },
        )
        self.assertEqual(
            statement.sql,
            'DELETE FROM "app"."users" WHERE "id" = %s::uuid',
        )
        self.assertEqual(statement.params, ("4d5e6f70-8888-4999-8aaa-111122223333",))
        self.assertEqual(statement.require_count, 1)

    def test_a_delete_without_filters_or_of_another_table_is_refused(self) -> None:
        with self.assertRaises(QueryError):
            build_delete("apollo", {"table": "patients", "filters": []})
        with self.assertRaises(AllowlistError):
            build_delete(
                MILO,
                {"table": "patients", "filters": [{"column": "doctor_id", "op": "eq", "value": "x"}]},
            )
        with self.assertRaises(AllowlistError):
            build_delete(
                "apollo",
                {"table": "permissions", "filters": [{"column": "user_type", "op": "eq", "value": "admin"}]},
            )
        with self.assertRaises(AllowlistError):
            build_delete(
                "apollo",
                {"table": "requests", "filters": [{"column": "id", "op": "eq", "value": "x"}]},
            )


if __name__ == "__main__":
    unittest.main()

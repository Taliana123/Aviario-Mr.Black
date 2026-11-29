import unittest

from app import MySQLCursor, MySQLRow, mysql_schema_statements


class FakeCursor:
    def __init__(self):
        self.rowcount = 1
        self.lastrowid = 7
        self.description = None
        self.query = None
        self.parameters = None
        self.closed = False

    def execute(self, query, parameters):
        self.query = query
        self.parameters = parameters
        self.description = None if query.startswith("INSERT") else ("id", "permission")

    def close(self):
        self.closed = True

    def fetchone(self):
        return {"id": 7, "permission": "birds_view"}

    def fetchall(self):
        return [{"id": 7, "permission": "birds_view"}]


class MySQLAdapterTests(unittest.TestCase):
    def test_mysql_schema_file_contains_all_app_tables_and_skips_database_switch(self):
        statements = mysql_schema_statements()
        self.assertEqual(len(statements), 10)
        self.assertTrue(all(statement.startswith("CREATE TABLE IF NOT EXISTS") for statement in statements))

    def test_mysql_rows_support_name_and_position_access(self):
        row = MySQLRow({"id": 7, "permission": "birds_view"})
        self.assertEqual(row["permission"], "birds_view")
        self.assertEqual(row[0], 7)

    def test_mysql_cursor_converts_placeholders_and_ignore_insert(self):
        cursor = FakeCursor()
        adapter = MySQLCursor(cursor)
        result = adapter.execute(
            "INSERT OR IGNORE INTO user_permissions(user_id, permission) VALUES(?, ?)",
            (7, "birds_view"),
        )

        self.assertIs(result, adapter)
        self.assertEqual(
            cursor.query,
            "INSERT IGNORE INTO user_permissions(user_id, permission) VALUES(%s, %s)",
        )
        self.assertEqual(cursor.parameters, (7, "birds_view"))
        self.assertEqual(adapter.lastrowid, 7)
        self.assertEqual(adapter.rowcount, 1)
        self.assertTrue(cursor.closed)

    def test_mysql_cursor_converts_rows_and_closes_after_read(self):
        cursor = FakeCursor()
        adapter = MySQLCursor(cursor).execute("SELECT id, permission FROM user_permissions")
        self.assertEqual(adapter.fetchone()[0], 7)
        self.assertTrue(cursor.closed)


if __name__ == "__main__":
    unittest.main()

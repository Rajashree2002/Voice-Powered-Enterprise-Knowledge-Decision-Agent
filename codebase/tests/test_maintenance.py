import unittest
from datetime import date
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from api.auth import CurrentUser
from api.access_control import allowed_repositories, ticket_visible
from api.maintenance import ReviewUpdate, ScheduleTask, can_review, can_schedule, maintenance_scope, next_due_date


class MaintenanceTests(unittest.TestCase):
    def test_early_and_late_completion_preserve_the_original_cadence(self):
        due = date(2026, 12, 2)
        self.assertEqual(next_due_date(due, 7, date(2026, 11, 30)), date(2026, 12, 9))
        self.assertEqual(next_due_date(due, 7, date(2026, 12, 9)), date(2026, 12, 16))
        self.assertEqual(next_due_date(due, 7, date(2026, 12, 18)), date(2026, 12, 23))

    def test_corrective_tasks_cannot_repeat(self):
        with self.assertRaises(ValidationError):
            ScheduleTask(kind="corrective", asset="CNC-02", title="Test",
                         due_date=date(2026, 12, 2), assigned_to=uuid4(), repeat_days=7)

    def test_only_plant_planners_and_admins_can_schedule(self):
        for roles, expected in (
            (["PLANT"], False),
            (["PLANT_MAINTENANCE_PLANNER"], False),
            (["PLANT", "PLANT_MAINTENANCE_PLANNER"], True),
            (["ADMIN"], True),
        ):
            user = CurrentUser(user_id=str(uuid4()), email="test@example.test", username="test",
                               department="Maintenance", access_roles=roles)
            self.assertEqual(can_schedule(user), expected, roles)

    def test_department_manager_and_admin_have_different_review_scope(self):
        user = CurrentUser(user_id=str(uuid4()), email="test@example.test", username="test",
                           role="manager", department="Operations")
        self.assertEqual(maintenance_scope(user), "department")
        self.assertTrue(can_review(user))
        admin = user.model_copy(update={"role": "admin"})
        self.assertEqual(maintenance_scope(admin), "all")
        self.assertFalse(can_review(admin))
        with self.assertRaises(HTTPException):
            maintenance_scope(user.model_copy(update={"department": None, "access_roles": []}))

    def test_rejecting_requires_a_reason(self):
        with self.assertRaises(ValidationError):
            ReviewUpdate(decision="rejected", note=" ")

    def test_maintenance_worker_does_not_inherit_plant_data_access(self):
        roles = ["EMPLOYEE", "MAINTENANCE_WORKER", "FINANCE"]
        user = CurrentUser(user_id=str(uuid4()), email="test@example.test", username="test",
                           department="Finance", access_roles=roles)
        self.assertEqual(maintenance_scope(user), "assigned")
        self.assertEqual(allowed_repositories(roles), ["Finance"])
        self.assertFalse(ticket_visible({"category": "Plant"}, roles))

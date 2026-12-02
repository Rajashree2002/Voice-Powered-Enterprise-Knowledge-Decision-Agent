ALTER TABLE maintenance_tasks ADD COLUMN IF NOT EXISTS department TEXT;
UPDATE maintenance_tasks AS task
SET department = COALESCE(NULLIF(BTRIM(u.department), ''), 'Maintenance')
FROM users AS u
WHERE u.user_id = task.assigned_to AND task.department IS NULL;
ALTER TABLE maintenance_tasks ALTER COLUMN department SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_maintenance_tasks_department
    ON maintenance_tasks (LOWER(department), status, due_date);

ALTER TABLE work_orders ADD COLUMN IF NOT EXISTS department TEXT;
UPDATE work_orders AS work
SET department = COALESCE(NULLIF(BTRIM(u.department), ''), 'Maintenance')
FROM users AS u
WHERE u.user_id = work.user_id AND work.department IS NULL;
ALTER TABLE work_orders ALTER COLUMN department SET DEFAULT 'Maintenance';
ALTER TABLE work_orders ALTER COLUMN department SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_work_orders_department ON work_orders (LOWER(department), created_at DESC);

CREATE TABLE IF NOT EXISTS maintenance_task_updates (
    request_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    task_id UUID NOT NULL REFERENCES maintenance_tasks(task_id),
    requested_by UUID NOT NULL REFERENCES users(user_id),
    action TEXT NOT NULL CHECK (action IN ('start', 'complete')),
    update_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewer_id UUID REFERENCES users(user_id),
    review_note TEXT NOT NULL DEFAULT '',
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at TIMESTAMPTZ,
    CHECK (
        (status = 'pending' AND reviewer_id IS NULL AND reviewed_at IS NULL)
        OR (status IN ('approved', 'rejected') AND reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_maintenance_one_pending_update
    ON maintenance_task_updates (task_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_maintenance_update_history
    ON maintenance_task_updates (task_id, requested_at DESC, request_id);

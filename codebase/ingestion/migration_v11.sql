CREATE TABLE IF NOT EXISTS maintenance_tasks (
    task_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    previous_task_id UUID UNIQUE REFERENCES maintenance_tasks(task_id),
    kind TEXT NOT NULL CHECK (kind IN ('preventive', 'corrective')),
    asset TEXT NOT NULL,
    title TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    due_date DATE NOT NULL,
    repeat_days INTEGER CHECK (repeat_days BETWEEN 1 AND 366),
    assigned_to UUID NOT NULL REFERENCES users(user_id),
    created_by UUID NOT NULL REFERENCES users(user_id),
    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'in_progress', 'completed', 'cancelled')),
    completion_note TEXT NOT NULL DEFAULT '',
    completed_by UUID REFERENCES users(user_id),
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (kind = 'preventive' OR repeat_days IS NULL)
);

CREATE INDEX IF NOT EXISTS idx_maintenance_tasks_queue ON maintenance_tasks (status, due_date, task_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_tasks_assignee ON maintenance_tasks (assigned_to, status, due_date, task_id);

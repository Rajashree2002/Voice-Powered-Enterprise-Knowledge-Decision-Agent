ALTER TABLE tickets ADD COLUMN IF NOT EXISTS requester_id UUID REFERENCES users(user_id) ON DELETE SET NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS assigned_to UUID REFERENCES users(user_id) ON DELETE SET NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS assigned_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_tickets_assigned_to ON tickets (assigned_to, assigned_at DESC);
CREATE INDEX IF NOT EXISTS idx_tickets_requester_id ON tickets (requester_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_maintenance_assignee_due ON maintenance_tasks (assigned_to, due_date);
CREATE INDEX IF NOT EXISTS idx_maintenance_review_recipient ON maintenance_task_updates (requested_by, reviewed_at DESC);
CREATE INDEX IF NOT EXISTS idx_documents_ready_ingested ON documents (ingested_at DESC) WHERE status = 'READY';

CREATE TABLE IF NOT EXISTS notification_reads (
    user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    notification_id TEXT NOT NULL,
    read_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, notification_id)
);

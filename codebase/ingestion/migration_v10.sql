INSERT INTO repositories (name, display_name, description)
VALUES ('Plant', 'Plant', 'Manufacturing pilot SOPs, manuals and maintenance tickets')
ON CONFLICT (name) DO NOTHING;

CREATE TABLE IF NOT EXISTS work_orders (
    order_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(user_id),
    machine TEXT NOT NULL,
    fault TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high')),
    kind TEXT NOT NULL CHECK (kind IN ('work_order', 'fault_log')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS spares (
    part_number TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity >= 0)
);

INSERT INTO spares (part_number, description, quantity) VALUES
    ('SP-CNC-02', 'CNC 2 spindle sensor', 4),
    ('CB-CNC-02', 'CNC 2 sensor cable', 0)
ON CONFLICT (part_number) DO NOTHING;

CREATE TABLE IF NOT EXISTS plant_knowledge_drafts (
    draft_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(user_id),
    machine TEXT NOT NULL,
    symptom TEXT NOT NULL,
    steps TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewer_id UUID REFERENCES users(user_id),
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- PostgreSQL initialization script for HR/IT Helpdesk Agent
CREATE TABLE IF NOT EXISTS employees (
    employee_id VARCHAR(16) PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    department VARCHAR(80) NOT NULL,
    role_title VARCHAR(120) NOT NULL,
    office_location VARCHAR(80) NOT NULL,
    manager_name VARCHAR(120) NOT NULL,
    annual_leave_total INT NOT NULL DEFAULT 20,
    annual_leave_used INT NOT NULL DEFAULT 0,
    sick_leave_total INT NOT NULL DEFAULT 10,
    sick_leave_used INT NOT NULL DEFAULT 0,
    casual_leave_total INT NOT NULL DEFAULT 6,
    casual_leave_used INT NOT NULL DEFAULT 0,
    -- Sensitive PII fields stored in DB to demonstrate mandatory PII redaction guardrail
    personal_email VARCHAR(160),
    personal_phone VARCHAR(32),
    pan_number VARCHAR(20),
    annual_salary_inr INT
);

CREATE TABLE IF NOT EXISTS it_assets (
    asset_id VARCHAR(24) PRIMARY KEY,
    employee_id VARCHAR(16) NOT NULL REFERENCES employees(employee_id),
    device_type VARCHAR(60) NOT NULL,
    model_name VARCHAR(120) NOT NULL,
    serial_number VARCHAR(80) NOT NULL,
    assigned_date DATE NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'Active'
);

CREATE TABLE IF NOT EXISTS helpdesk_tickets (
    ticket_id VARCHAR(24) PRIMARY KEY,
    employee_id VARCHAR(16) NOT NULL REFERENCES employees(employee_id),
    category VARCHAR(32) NOT NULL,
    priority VARCHAR(24) NOT NULL,
    summary TEXT NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'Open',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO employees (
    employee_id, full_name, department, role_title, office_location, manager_name,
    annual_leave_total, annual_leave_used, sick_leave_total, sick_leave_used,
    casual_leave_total, casual_leave_used, personal_email, personal_phone, pan_number, annual_salary_inr
) VALUES
('E101', 'Aarav Sharma', 'Engineering', 'Senior Backend Engineer', 'Delhi', 'Neha Kapoor', 20, 6, 10, 2, 6, 1, 'aarav.sharma.personal@gmail.com', '+91-9811012345', 'ABCDE1234F', 2400000),
('E102', 'Priya Nair', 'Product Engineering', 'AI Software Engineer', 'Bangalore', 'Rohan Mehta', 20, 8, 10, 3, 6, 2, 'priya.nair92@gmail.com', '+91-9845098765', 'FGHIJ5678K', 2100000),
('E103', 'Kabir Verma', 'IT Security', 'Security Analyst', 'Delhi', 'Neha Kapoor', 20, 4, 10, 1, 6, 0, 'kabir.verma@outlook.com', '+91-9871234560', 'KLMNO9012P', 1800000),
('E104', 'Ananya Iyer', 'Design', 'Product Designer', 'Bangalore', 'Rohan Mehta', 20, 11, 10, 4, 6, 3, 'ananya.iyer@gmail.com', '+91-9900112233', 'PQRST3456Q', 1950000),
('E105', 'Vikram Joshi', 'Operations', 'People Operations Lead', 'Delhi', 'Alok Sharma', 20, 5, 10, 0, 6, 2, 'vikram.joshi@gmail.com', '+91-9810998877', 'UVWXY7890Z', 1650000)
ON CONFLICT (employee_id) DO NOTHING;

INSERT INTO it_assets (asset_id, employee_id, device_type, model_name, serial_number, assigned_date, status) VALUES
('AST-201', 'E101', 'Laptop', 'MacBook Pro 14 M3 Pro', 'SN-MBP-8831A', '2025-03-10', 'Active'),
('AST-202', 'E102', 'Laptop', 'MacBook Pro 14 M3', 'SN-MBP-9924B', '2025-06-15', 'Active'),
('AST-203', 'E102', 'Monitor', 'Dell UltraSharp 27 4K', 'SN-DEL-4410C', '2025-06-15', 'Active'),
('AST-204', 'E103', 'Laptop', 'Lenovo ThinkPad X1 Carbon Gen 12', 'SN-LNV-7721D', '2025-02-01', 'Active'),
('AST-205', 'E104', 'Laptop', 'MacBook Pro 16 M3 Max', 'SN-MBP-5509E', '2025-08-20', 'Active')
ON CONFLICT (asset_id) DO NOTHING;

INSERT INTO helpdesk_tickets (ticket_id, employee_id, category, priority, summary, status) VALUES
('HD-1001', 'E102', 'IT', 'Medium', 'Requesting Docker Desktop license activation on corporate MacBook', 'In Progress'),
('HD-1002', 'E104', 'HR', 'Low', 'Clarification on Q4 internet reimbursement invoice upload', 'Resolved')
ON CONFLICT (ticket_id) DO NOTHING;

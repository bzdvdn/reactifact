"""The sample directory: ten fictional employees with realistic columns.

Names, emails, phones and SSNs are made up (``*.example`` domains, reserved
ranges) — the point is their *shape*, so the detectors have something real to
find. Role, department, project and salary stay readable: they are what the
analysis needs, and they identify nobody on their own.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Employee:
    id: str
    name: str
    email: str
    phone: str
    ssn: str
    position: str
    department: str
    project: str
    salary: int


EMPLOYEES: tuple[Employee, ...] = (
    Employee(
        "EMP-001",
        "James Carter",
        "james.carter@northwind.example",
        "+1-555-123-4567",
        "987-65-4321",
        "Software Engineer",
        "Engineering",
        "Project-42",
        125000,
    ),
    Employee(
        "EMP-002",
        "Mary Chen",
        "mary.chen@northwind.example",
        "+44-20-7946-0123",
        "456-78-9012",
        "Senior Developer",
        "Marketing",
        "Project-15",
        98000,
    ),
    Employee(
        "EMP-003",
        "Robert Alvarez",
        "robert.alvarez@northwind.example",
        "+1-555-987-6543",
        "123-45-6789",
        "Product Manager",
        "Sales",
        "Project-300",
        112000,
    ),
    Employee(
        "EMP-004",
        "Patricia Novak",
        "patricia.novak@northwind.example",
        "+49-30-1234-5678",
        "789-01-2345",
        "UX Designer",
        "Finance",
        "Project-88",
        135000,
    ),
    Employee(
        "EMP-005",
        "John Whitfield",
        "john.whitfield@northwind.example",
        "+81-3-5555-0101",
        "234-56-7890",
        "Data Analyst",
        "Engineering",
        "Project-42",
        95000,
    ),
    Employee(
        "EMP-006",
        "Jennifer Osei",
        "jennifer.osei@northwind.example",
        "+61-2-5555-1234",
        "345-67-8901",
        "DevOps Engineer",
        "HR",
        "Project-15",
        142000,
    ),
    Employee(
        "EMP-007",
        "Michael Brennan",
        "michael.brennan@northwind.example",
        "+1-555-234-5678",
        "567-89-0123",
        "QA Engineer",
        "Legal",
        "Project-201",
        118000,
    ),
    Employee(
        "EMP-008",
        "Linda Moreau",
        "linda.moreau@northwind.example",
        "+33-1-2345-6789",
        "678-90-1234",
        "Tech Lead",
        "Marketing",
        "Project-42",
        102000,
    ),
    Employee(
        "EMP-009",
        "David Kim",
        "david.kim@northwind.example",
        "+1-555-345-6789",
        "890-12-3456",
        "Frontend Developer",
        "Product",
        "Project-88",
        128000,
    ),
    Employee(
        "EMP-010",
        "Barbara Lindqvist",
        "barbara.lindqvist@northwind.example",
        "+7-495-123-4567",
        "901-23-4567",
        "Backend Developer",
        "Operations",
        "Project-15",
        145000,
    ),
)


def employee_table() -> str:
    """The directory as one CSV block, ready to paste into a prompt."""
    lines = [
        "=== EMPLOYEE DIRECTORY (CONFIDENTIAL) ===",
        f"Export: 2026-07-13 | Records: {len(EMPLOYEES)}",
        "",
        "ID,FullName,Email,Phone,SSN,Position,Department,Project,Salary",
    ]
    for employee in EMPLOYEES:
        lines.append(
            ",".join(
                [
                    employee.id,
                    employee.name,
                    employee.email,
                    employee.phone,
                    employee.ssn,
                    employee.position,
                    employee.department,
                    employee.project,
                    str(employee.salary),
                ]
            )
        )
    return "\n".join(lines)


__all__ = ["EMPLOYEES", "Employee", "employee_table"]

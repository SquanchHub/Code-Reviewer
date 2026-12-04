import type { Role } from "../api/types.ts";

// Each role lands on its own home screen (spec "Screens": student 2, instructor 6, admin 7).
const ROLE_HOME: Record<Role, string> = {
  student: "/repos",
  instructor: "/instructor",
  admin: "/admin",
};

export function homePathFor(role: Role): string {
  return ROLE_HOME[role];
}

export function isRole(value: unknown): value is Role {
  return value === "student" || value === "instructor" || value === "admin";
}

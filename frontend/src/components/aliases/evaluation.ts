import type { Result } from "@/lib/api/generated";

export type Row = Result & { target: string; example: number; repeat: number };

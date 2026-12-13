export const PLACEHOLDER: string;
export const SCHEMA: number;
export const VERSION_RE: RegExp;
export function versionOf(source: string): string;
export function stamp(source: string): { source: string; version: string };
export function stampDist(distDir: string): string | null;

/** Type declarations for scripts/generate-types.mjs (used by the drift test). */
export interface MergedSchema {
  title: string;
  type: string;
  additionalProperties: boolean;
  definitions: Record<string, unknown>;
  count: number;
  files: number;
}
export function buildSchema(): Promise<MergedSchema>;
export function render(): Promise<string>;

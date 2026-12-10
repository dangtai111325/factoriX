export interface Shape {
  kind: string;
  area(): number;
}

export function beta(value: number): number {
  return value;
}

export enum Level {
  Low,
  High,
}

export type Alias = Shape | null;

import { beta } from './b';
import type { Shape } from './b';
import React from 'react';

export class Alpha {
  run(): number {
    return beta(1);
  }
}

export function outer(): void {
  function inner(): void {}
  inner();
}

export const fetchAll = async (): Promise<void> => {
  alphaThing();
};

const missingModule = () => require('./nope');

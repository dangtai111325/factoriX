import { Route, Routes } from 'react-router-dom';
import { Widget } from './widget';
import { beta } from './b.js';

export function Screen() {
  return (
    <Routes>
      <Route path="/alpha" element={<Widget />} />
      <Route path="/beta" element={<div />} />
    </Routes>
  );
}

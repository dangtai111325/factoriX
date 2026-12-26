import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { AuthProvider } from './features/auth';
import { InstallationProvider } from './features/installation';
import { App } from './App';
import '@fontsource-variable/inter';
import '@fontsource-variable/jetbrains-mono';
import './index.css';
import { loadFirstRunHandoff } from './features/installation/firstRun';

loadFirstRunHandoff();

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <InstallationProvider>
          <App />
        </InstallationProvider>
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>
);

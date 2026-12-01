/**
 * AdminDashboard — real render test (not mocking the component).
 * Verifies the system-administration workspace opens on the correct tab and
 * reads live data honestly; it does NOT test app-level auth (see App).
 */
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const okJson = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => '' });

vi.mock('../api/apiClient', () => ({
  api: {
    listUsers: vi.fn(() => Promise.resolve(okJson([]))),
    adminDashboard: vi.fn(() => Promise.resolve(okJson({ total_users: 3 }))),
    health: vi.fn(() => Promise.resolve(okJson({ status: 'healthy' }))),
    securityOverview: vi.fn(() => Promise.resolve(okJson({ database: { status: 'ok' }, authentication: { failed_logins: 0 } }))),
    modelPerformanceDashboard: vi.fn(() => Promise.resolve(okJson({ model_versions: [] }))),
    ocrOverview: vi.fn(() => Promise.resolve(okJson({}))),
    auditLogs: vi.fn(() => Promise.resolve(okJson([]))),
  },
}));

import AdminDashboard from '../components/dashboards/AdminDashboard.jsx';
import { api } from '../api/apiClient';

beforeEach(() => { sessionStorage.clear(); vi.clearAllMocks(); });

describe('AdminDashboard (system admin page)', () => {
  it('opens on Administration Overview for activeTab=admin-overview', async () => {
    render(<AdminDashboard activeTab="admin-overview" />);
    expect(screen.getByText(/System Administration Workspace/i)).toBeTruthy();
    // maps admin-overview -> administration-overview
    await waitFor(() => expect(screen.getByRole('button', { name: /Administration Overview/i }).className).toMatch(/C8102E/));
    // reads live API; nothing invented
    await waitFor(() => expect(api.adminDashboard).toHaveBeenCalled());
    expect(screen.getByText(/no service status is assumed/i)).toBeTruthy();
  });

  it('shows real users list on User Management (does not break when empty)', async () => {
    render(<AdminDashboard activeTab="user-management" />);
    await waitFor(() => expect(api.listUsers).toHaveBeenCalled());
    // internal nav to user-management is active
    expect(screen.getByRole('button', { name: /^User Management$/i })).toBeTruthy();
  });


  it('renders Total Users from real /departmental/admin shape (users.total, no object child)', async () => {
    // Real backend returns users:{total,active,inactive,by_role}, NOT total_users.
    api.adminDashboard.mockResolvedValueOnce(
      okJson({ users: { total: 6, active: 5, inactive: 1, by_role: [] } })
    );
    render(<AdminDashboard activeTab="admin-overview" />);
    // Must not throw "Objects are not valid as a React child"; renders scalar 6.
    await waitFor(() => expect(screen.getByText('Total Users')).toBeTruthy());
    await waitFor(() => expect(screen.getByText('6')).toBeTruthy());
  });
  it('internal navigation switches section without leaving the page', async () => {
    render(<AdminDashboard activeTab="admin-overview" />);
    fireEvent.click(screen.getByRole('button', { name: /^Roles & Permissions$/i }));
    await waitFor(() => expect(screen.getByRole('button', { name: /^Roles & Permissions$/i }).className).toMatch(/C8102E/));
  });
});

import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { App } from '../App';

describe('App', () => {
  it('renders the executive overview and primary navigation on root route', async () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      screen.getByRole('navigation', { name: 'Primary navigation' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Sign in to view Executive Overview' }),
    ).toBeInTheDocument();
  });

  it('renders secondary routes for UDIOS modules', async () => {
    render(
      <MemoryRouter initialEntries={['/pricing']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole('heading', { name: 'Sign in to view Pricing Guardrails' }),
    ).toBeInTheDocument();
  });
});

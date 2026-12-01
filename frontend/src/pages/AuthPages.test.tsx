import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

async function loginPage() {
  // Imported after the env stub (and module reset), so the page reads it, and
  // with the same AuthProvider module instance as the render helper.
  const { LoginPage } = await import('./AuthPages')
  const { renderAt } = await import('../test/render')
  renderAt('/login', [{ path: '/login', element: <LoginPage /> }])
}

describe('Demo account buttons', () => {
  it('fill in the public seed password when running locally', async () => {
    await loginPage()
    await userEvent.click(screen.getByRole('button', { name: 'Fill in the demo customer' }))
    expect(screen.getByLabelText('Email')).toHaveValue('customer@quickserve.dev')
    expect(screen.getByLabelText('Password')).toHaveValue('customer-pass-123')
  })

  it('fill in only the email on the live site, where the passwords are secret', async () => {
    vi.stubEnv('DEV', false)
    await loginPage()
    expect(screen.getByText(/ask whoever shared this site for the password/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Use the demo rider' }))
    expect(screen.getByLabelText('Email')).toHaveValue('rider@quickserve.dev')
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByLabelText('Password')).toHaveFocus()
  })

  it('include the admin account, which opens Rider Management', async () => {
    vi.stubEnv('DEV', false)
    await loginPage()
    await userEvent.click(screen.getByRole('button', { name: 'Use the demo admin' }))
    expect(screen.getByLabelText('Email')).toHaveValue('admin@quickserve.dev')
    expect(screen.getByLabelText('Password')).toHaveValue('')
  })
})

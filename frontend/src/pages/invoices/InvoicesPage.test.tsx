import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { InvoicesPage } from './InvoicesPage'
import { listInvoices, generateInvoice } from '../../api/invoices'
import { useAuthStore } from '../../store/auth'

vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../api/invoices', () => ({
  listInvoices: vi.fn(),
  generateInvoice: vi.fn(),
}))
// usePermission may read other state; stub to a permissive can().
vi.mock('../../hooks/usePermission', () => ({ usePermission: () => ({ can: () => false }) }))

function setRole(role: string) {
  useAuthStore.setState({ user: { id: 9, role } as never })
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <InvoicesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return client
}

describe('InvoicesPage — searching', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(listInvoices).mockResolvedValue({ count: 0, next: null, previous: null, results: [] })
    setRole('gym_manager')
  })

  it('sends what was typed, and says so when nothing matches', async () => {
    renderPage()
    expect(await screen.findByText('No invoices found')).toBeInTheDocument()

    await userEvent.type(screen.getByPlaceholderText('Search invoices...'), 'aroha')

    await waitFor(() =>
      expect(listInvoices).toHaveBeenLastCalledWith(expect.objectContaining({ search: 'aroha', page: 1 })),
    )
    expect(await screen.findByText('No invoices match these filters')).toBeInTheDocument()
    expect(screen.queryByText('No invoices found')).not.toBeInTheDocument()

    // One beside the filters, one in the message.
    const clear = screen.getAllByRole('button', { name: 'Clear Filters' })
    expect(clear).toHaveLength(2)
    await userEvent.click(clear[1])
    expect(screen.getByPlaceholderText('Search invoices...')).toHaveValue('')
    // Still showing the old results, so not "no invoices" yet.
    expect(screen.queryByText('No invoices found')).not.toBeInTheDocument()
    expect(await screen.findByText('No invoices found')).toBeInTheDocument()
  })

  it('says a search failed rather than that nothing matched', async () => {
    renderPage()
    await screen.findByText('No invoices found')

    vi.mocked(listInvoices).mockRejectedValue(new Error('500'))
    await userEvent.type(screen.getByPlaceholderText('Search invoices...'), 'aroha')

    expect(await screen.findByText("Couldn't load invoices")).toBeInTheDocument()
    expect(screen.queryByText('No invoices match these filters')).not.toBeInTheDocument()

    vi.mocked(listInvoices).mockResolvedValue({ count: 0, next: null, previous: null, results: [] })
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No invoices match these filters')).toBeInTheDocument()
  })

  it('keeps the list on screen when refreshing it fails', async () => {
    vi.mocked(listInvoices).mockResolvedValue({
      count: 1, next: null, previous: null,
      results: [{
        id: 1, invoice_number: 'INV-20260601-ABCD', instructor_name: 'Aroha Ngata', status: 'draft',
        period_start: '2026-06-01', period_end: '2026-06-30', total_amount: '50.00',
      } as never],
    })
    const client = renderPage()
    await screen.findByText('INV-20260601-ABCD')

    vi.mocked(listInvoices).mockRejectedValue(new Error('offline'))
    await client.refetchQueries({ queryKey: ['invoices'] })

    await waitFor(() =>
      expect(client.getQueryCache().getAll().some((query) => query.state.status === 'error')).toBe(true),
    )
    expect(screen.getByText('INV-20260601-ABCD')).toBeInTheDocument()
    expect(screen.queryByText("Couldn't load invoices")).not.toBeInTheDocument()
  })
})

describe('InvoicesPage — instructor generate (invoice redesign)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(listInvoices).mockResolvedValue({ count: 0, next: null, previous: null, results: [] })
    vi.mocked(generateInvoice).mockResolvedValue({ id: 7 } as never)
  })

  it('shows a Generate Invoice action for instructors and generates for a period', async () => {
    setRole('instructor')
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /generate invoice/i }))
    expect(await screen.findByLabelText('Period start')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^generate$/i }))

    await waitFor(() =>
      expect(generateInvoice).toHaveBeenCalledWith(
        expect.objectContaining({ period_start: expect.any(String), period_end: expect.any(String) }),
      ),
    )
  })

  it('does not show Generate for managers', async () => {
    setRole('gym_manager')
    renderPage()
    await screen.findByText('All Invoices')
    expect(screen.queryByRole('button', { name: /generate invoice/i })).not.toBeInTheDocument()
  })
})

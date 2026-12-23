import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { InvoiceDetailPage } from './InvoiceDetailPage'
import { approveInvoice, getInvoice, submitInvoice, markInvoicePaid } from '../../api/invoices'
import { useAuthStore } from '../../store/auth'
import type { Invoice } from '../../types'

vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../api/invoices', () => ({
  getInvoice: vi.fn(),
  submitInvoice: vi.fn(),
  markInvoicePaid: vi.fn(),
  approveInvoice: vi.fn(),
  rejectInvoice: vi.fn(),
  downloadInvoicePdf: vi.fn(),
}))

function makeInvoice(overrides: Partial<Invoice> = {}): Invoice {
  return {
    id: 1, invoice_number: 'INV-1', instructor: 5, instructor_name: 'Jane',
    period_start: '2026-06-01', period_end: '2026-06-14', status: 'draft',
    total_amount: '50.00', class_count: 1, submitted_at: null, notes: '',
    line_items: [], approvals: [], approval_history: [],
    ...overrides,
  } as Invoice
}

function setRole(role: string) {
  useAuthStore.setState({ user: { id: 9, role } as never })
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/invoices/1']}>
        <Routes>
          <Route path="/invoices/:id" element={<InvoiceDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('InvoiceDetailPage (invoice redesign)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('lets an instructor submit a draft', async () => {
    setRole('instructor')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'draft' }))
    vi.mocked(submitInvoice).mockResolvedValue(makeInvoice({ status: 'submitted' }))
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^submit$/i }))
    await waitFor(() => expect(submitInvoice).toHaveBeenCalledWith(1))
  })

  it('shows the rejection banner on a rejected invoice', async () => {
    setRole('instructor')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'rejected', rejection_reason: 'Missing data' }))
    renderPage()
    expect(await screen.findByText(/Missing data/)).toBeInTheDocument()
  })

  it('shows the flagged-edits warning to a manager', async () => {
    setRole('gym_manager')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted', has_flagged_items: true }))
    renderPage()
    expect(await screen.findByTestId('flagged-warning')).toBeInTheDocument()
  })

  it('does NOT show Approve to an instructor on a submitted invoice', async () => {
    setRole('instructor')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted' }))
    renderPage()
    await screen.findByText('INV-1')
    expect(screen.queryByRole('button', { name: /^approve$/i })).not.toBeInTheDocument()
  })

  it('shows Approve to a manager on a submitted invoice', async () => {
    setRole('gym_manager')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted' }))
    renderPage()
    expect(await screen.findByRole('button', { name: /^approve$/i })).toBeInTheDocument()
  })

  it('lets payroll mark a manager-approved invoice paid', async () => {
    setRole('payroll')
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'manager_approved' }))
    vi.mocked(markInvoicePaid).mockResolvedValue(makeInvoice({ status: 'paid' }))
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /mark paid/i }))
    // Modal opens; confirm.
    const confirmButtons = await screen.findAllByRole('button', { name: /mark paid/i })
    await userEvent.click(confirmButtons[confirmButtons.length - 1])
    await waitFor(() => expect(markInvoicePaid).toHaveBeenCalledWith(1, expect.objectContaining({ payment_reference: expect.any(String) })))
  })
})

describe('InvoiceDetailPage: a class on more than one invoice', () => {
  const duplicate = {
    id: 44, timetable_event: 3, class_name: 'Spin', class_time: '9 Jun 2026, 9:00am',
    invoice: 2, invoice_number: 'INV-2', invoice_status: 'paid' as const, instructor_name: 'Sam',
  }

  beforeEach(() => {
    vi.clearAllMocks()
    setRole('gym_manager')
  })

  it('names the other instructor and makes the manager confirm', async () => {
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted', duplicate_classes: [duplicate] }))
    vi.mocked(approveInvoice).mockResolvedValue(makeInvoice({ status: 'manager_approved' }))
    renderPage()

    const warning = await screen.findByTestId('duplicate-warning')
    expect(warning).toHaveTextContent('1 class is also on another invoice')
    expect(warning).toHaveTextContent('INV-2 for Sam (Paid)')

    await userEvent.click(screen.getByRole('button', { name: /^approve$/i }))
    expect(approveInvoice).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole('button', { name: 'Confirm and approve' }))
    await waitFor(() => expect(approveInvoice).toHaveBeenCalledWith(1, [44]))
  })

  it('shows the list when a duplicate turned up after the page loaded', async () => {
    vi.mocked(getInvoice)
      .mockResolvedValueOnce(makeInvoice({ status: 'submitted' }))
      .mockResolvedValue(makeInvoice({ status: 'submitted', duplicate_classes: [duplicate] }))
    vi.mocked(approveInvoice).mockRejectedValue({ response: { status: 409, data: { code: 'duplicate_classes' } } })
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^approve$/i }))

    expect(await screen.findByRole('dialog', { name: 'Approve INV-1 with duplicate classes?' })).toHaveTextContent('Sam')
  })

  it('closes the window when following the link to the other invoice', async () => {
    vi.mocked(getInvoice).mockImplementation(async (id) => id === 1
      ? makeInvoice({ status: 'submitted', duplicate_classes: [duplicate] })
      : makeInvoice({ id: 2, invoice_number: 'INV-2', status: 'submitted' }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: /^approve$/i }))

    await userEvent.click(within(screen.getByRole('dialog')).getByRole('link', { name: 'INV-2' }))

    expect(await screen.findByText('INV-2')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('says which class still needs an instructor', async () => {
    const detail = 'Say who taught Spin on the Cover Board before approving this invoice.'
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted' }))
    vi.mocked(approveInvoice).mockRejectedValue({
      response: { status: 409, data: { code: 'teacher_not_confirmed', detail } },
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: /^approve$/i }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(detail)
    expect(within(alert).getByRole('link', { name: 'Go to the Cover Board' })).toHaveAttribute('href', '/cover')
  })

  it('approves straight away when there is none', async () => {
    vi.mocked(getInvoice).mockResolvedValue(makeInvoice({ status: 'submitted' }))
    vi.mocked(approveInvoice).mockResolvedValue(makeInvoice({ status: 'manager_approved' }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: /^approve$/i }))
    await waitFor(() => expect(approveInvoice).toHaveBeenCalledWith(1, []))
  })
})

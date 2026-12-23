import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { UncoveredClassesPanel } from './UncoveredClassesPanel'
import { assignInstructor, cancelEvent, listUncoveredClasses } from '../../api/timetable'

vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../api/timetable', () => ({
  listUncoveredClasses: vi.fn(), assignInstructor: vi.fn(), cancelEvent: vi.fn(),
}))

const spin = {
  id: 7, class_type_name: 'Spin', date: '2026-06-09', start_time: '09:00', site_name: 'Studio 1',
  instructor: 1, instructor_name: 'Alex Away', attendance_count: 12,
}
const yoga = { ...spin, id: 8, class_type_name: 'Yoga', instructor: null, instructor_name: null, attendance_count: null }

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}><UncoveredClassesPanel /></QueryClientProvider>,
  )
}

describe('UncoveredClassesPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(listUncoveredClasses).mockResolvedValue({
      count: 2, results: [spin, yoga],
      teachers: [{ id: 1, name: 'Alex Away' }, { id: 2, name: 'Cam Cover' }],
    } as never)
  })

  it('shows who was away and how many came', async () => {
    renderPanel()
    expect(await screen.findByText('Finished classes with no confirmed instructor (2)')).toBeInTheDocument()
    expect(screen.getByText('Cover was needed for Alex Away · 12 attended')).toBeInTheDocument()
    expect(screen.getByText('No instructor was assigned')).toBeInTheDocument()
  })

  it('records who taught the class', async () => {
    vi.mocked(assignInstructor).mockResolvedValue({} as never)
    renderPanel()
    const select = await screen.findByLabelText('Who taught Spin, Tue 9 Jun?')
    expect(within(select).getByRole('option', { name: 'Alex Away (taught it after all)' })).toBeInTheDocument()
    // Listed once, not again under their plain name.
    expect(within(select).queryByRole('option', { name: 'Alex Away' })).not.toBeInTheDocument()

    const confirm = screen.getAllByRole('button', { name: 'Confirm' })[0]
    expect(confirm).toBeDisabled()
    await userEvent.selectOptions(select, 'Cam Cover')
    await userEvent.click(confirm)

    await waitFor(() => expect(assignInstructor).toHaveBeenCalledWith(7, 2))
  })

  it('asks before marking a class as not run', async () => {
    vi.mocked(cancelEvent).mockResolvedValue({} as never)
    renderPanel()
    await userEvent.click((await screen.findAllByRole('button', { name: "Didn't run" }))[1])
    expect(cancelEvent).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Mark as not run' }))
    await waitFor(() => expect(cancelEvent).toHaveBeenCalledWith(8, 'Class did not run'))
  })

  it('takes no space when there is nothing to settle', async () => {
    vi.mocked(listUncoveredClasses).mockResolvedValue({ count: 0, results: [], teachers: [] })
    const { container } = renderPanel()
    await waitFor(() => expect(listUncoveredClasses).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('says so when the list could not be loaded', async () => {
    vi.mocked(listUncoveredClasses).mockRejectedValue(new Error('down'))
    renderPanel()
    expect(await screen.findByText(/Couldn't check for finished classes/)).toBeInTheDocument()
  })
})

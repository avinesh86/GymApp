import React, { useEffect, useRef, useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { format } from 'date-fns'
import { AlertTriangle } from 'lucide-react'
import {
  assignInstructor, cancelEvent, listUncoveredClasses, type UncoveredClasses,
} from '../../api/timetable'
import { CoverBonusOption } from './CoverBonusOption'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { errorDetail } from '../../lib/apiError'
import { parseDateOnly } from '../../lib/gymTime'

/** Under 'timetable-events' so any change to a class refreshes it too. */
export const UNCOVERED_KEY = ['timetable-events', 'uncovered']

/** Few at first, so a long list doesn't bury the board below it. */
const SHOWN_AT_FIRST = 5
/** Then this many at a time, back to the oldest. */
const PAGE = 50

/**
 * Finished classes nobody is confirmed as having taught.
 *
 * They stay off every invoice until a manager says who taught, so the
 * instructor who was away isn't paid for them.
 */
export function UncoveredClassesPanel() {
  const [shown, setShown] = useState(SHOWN_AT_FIRST)
  const limit = Math.max(shown, PAGE)
  const { data, isError, refetch, isPlaceholderData } = useQuery({
    queryKey: [...UNCOVERED_KEY, limit],
    queryFn: () => listUncoveredClasses(limit),
    placeholderData: keepPreviousData,
  })
  const [settledSome, setSettledSome] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const list = useRef<HTMLUListElement>(null)

  const firstNewRow = useRef<number | null>(null)
  const rows = data?.results.slice(0, shown) ?? []

  // "Show more" can go once pressed, so focus moves on to the first row it added.
  useEffect(() => {
    if (firstNewRow.current === null || rows.length <= firstNewRow.current) return
    list.current?.querySelectorAll('select')[firstNewRow.current]?.focus()
    firstNewRow.current = null
  }, [rows.length])

  // Once only, or it would take focus from whatever is used next.
  const allSettled = settledSome && data?.count === 0
  const allSettledMessage = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (allSettled) allSettledMessage.current?.focus()
  }, [allSettled])

  function showMore() {
    firstNewRow.current = rows.length
    setShown(shown === SHOWN_AT_FIRST ? PAGE : shown + PAGE)
  }

  if (isError) {
    return (
      <div role="alert" className="mb-8 flex flex-wrap items-center gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
        Couldn't check for finished classes that had no cover.
        <Button size="sm" variant="secondary" className="min-h-[44px]" onClick={() => refetch()}>Try again</Button>
      </div>
    )
  }
  if (!data) return null
  if (data.count === 0) {
    if (!settledSome) return null
    return (
      <p
        ref={allSettledMessage}
        tabIndex={-1}
        role="status"
        className="mb-8 rounded-xl border border-green-200 bg-green-50 px-4 py-3 text-sm text-green-800 focus:outline-none"
      >
        Every finished class now has a confirmed instructor.
      </p>
    )
  }
  const more = Math.min(shown === SHOWN_AT_FIRST ? PAGE : shown + PAGE, data.count) - rows.length

  return (
    <section className="mb-8 rounded-xl border border-red-200 bg-white" aria-labelledby="uncovered-heading">
      <div className="border-b border-red-100 bg-red-50 px-4 py-3 rounded-t-xl">
        <h2 id="uncovered-heading" ref={heading} tabIndex={-1} className="flex items-center gap-2 text-sm font-semibold text-red-800 focus:outline-none">
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
          Finished classes with no confirmed instructor ({data.count})
        </h2>
        <p className="mt-1 text-xs text-red-700">
          Nobody is paid for these until you choose who taught each class, or mark it as not run.
        </p>
      </div>
      <ul ref={list} className="divide-y divide-gray-100">
        {rows.map((event) => (
          <UncoveredRow
            key={event.id}
            event={event}
            teachers={data.teachers}
            // The row is about to go, and keyboard focus would go with it.
            onSettled={() => { setSettledSome(true); heading.current?.focus() }}
          />
        ))}
      </ul>
      {rows.length < data.count && (
        <div className="border-t border-gray-100 px-4 py-2">
          <Button size="sm" variant="secondary" className="min-h-[44px]" isLoading={isPlaceholderData} onClick={showMore}>
            Show {more} more
          </Button>
        </div>
      )}
    </section>
  )
}

interface UncoveredRowProps {
  event: UncoveredClasses['results'][number]
  teachers: UncoveredClasses['teachers']
  onSettled: () => void
}

function UncoveredRow({ event, teachers, onSettled }: UncoveredRowProps) {
  const queryClient = useQueryClient()
  const [taughtBy, setTaughtBy] = useState('')
  const [addBonus, setAddBonus] = useState(false)
  const [confirmingNotRun, setConfirmingNotRun] = useState(false)
  const label = `${event.class_type_name}, ${format(parseDateOnly(event.date), 'EEE d MMM')} at ${event.start_time}`

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
    queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
    queryClient.invalidateQueries({ queryKey: ['attendance'] })
  }

  const { mutate: confirmTeacher, isPending: isConfirming } = useMutation({
    mutationFn: () => assignInstructor(event.id, Number(taughtBy), canAddBonus && addBonus),
    onSuccess: () => { onSettled(); refresh(); toast.success('Instructor confirmed') },
    // Refreshed too: it usually failed because someone else settled the class.
    onError: (err) => { refresh(); toast.error(errorDetail(err, 'Failed to save who taught this class')) },
  })
  const { mutate: markNotRun, isPending: isCancelling } = useMutation({
    mutationFn: () => cancelEvent(event.id, 'Class did not run'),
    onSuccess: () => {
      setConfirmingNotRun(false); onSettled(); refresh(); toast.success('Class marked as not run')
    },
    onError: (err) => { refresh(); toast.error(errorDetail(err, 'Failed to update this class')) },
  })
  const isSaving = isConfirming || isCancelling

  // Someone taken off the class is remembered as its original instructor.
  const wasTeaching = event.instructor_name || event.original_instructor_name
  const original = event.instructor ?? event.original_instructor ?? null
  const others = teachers.filter((s) => s.id !== original)
  // Only someone covering can be given it, not whoever was down to teach.
  const canAddBonus = Number(event.cover_bonus_available) > 0 && !!taughtBy && Number(taughtBy) !== original

  return (
    <li className="flex flex-col gap-3 px-4 py-3 lg:flex-row lg:items-center lg:justify-between">
      <div className="min-w-0">
        <p className="text-sm font-semibold text-gray-900">{event.class_type_name}</p>
        <p className="text-xs text-gray-500">
          {format(parseDateOnly(event.date), 'EEE d MMM yyyy')} · {event.start_time}
          {event.site_name ? ` · ${event.site_name}` : ''}
        </p>
        <p className="text-xs text-gray-500">
          {wasTeaching ? `Cover was needed for ${wasTeaching}` : 'No instructor was assigned'}
          {event.attendance_count != null ? ` · ${event.attendance_count} attended` : ''}
        </p>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center lg:justify-end">
        <select
          aria-label={`Who taught ${label}?`}
          value={taughtBy}
          disabled={isSaving}
          onChange={(e) => setTaughtBy(e.target.value)}
          className="w-full rounded-lg border border-gray-300 bg-white min-h-[44px] px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-cyan-500 disabled:opacity-50 sm:w-56"
        >
          <option value="">Who taught it?</option>
          {others.map((s) => <option key={s.id} value={s.id}>{s.name}{s.active ? '' : ' (inactive)'}</option>)}
          {original && <option value={original}>{wasTeaching} (taught it after all)</option>}
        </select>
        {canAddBonus && (
          <CoverBonusOption
            amount={event.cover_bonus_available!} classLabel={label}
            checked={addBonus} onChange={setAddBonus} disabled={isSaving}
            isEarned={Number(taughtBy) === event.cover_bonus_earned_by}
          />
        )}
        <div className="flex gap-2">
          <Button
            size="sm" className="min-h-[44px]" aria-label={`Confirm who taught ${label}`}
            disabled={!taughtBy || isSaving} isLoading={isConfirming} onClick={() => confirmTeacher()}
          >
            Confirm
          </Button>
          <Button
            size="sm" variant="secondary" className="min-h-[44px]" aria-label={`Didn't run: ${label}`}
            disabled={isSaving} onClick={() => setConfirmingNotRun(true)}
          >
            Didn't run
          </Button>
        </div>
      </div>
      <ConfirmDialog
        isOpen={confirmingNotRun}
        onClose={() => setConfirmingNotRun(false)}
        onConfirm={() => markNotRun()}
        title="Class didn't run?"
        message={
          `${label} will be marked as cancelled, and nobody will be paid for it.` +
          (event.attendance_count ? ` Its recorded attendance is ${event.attendance_count}, so check it really didn't run.` : '')
        }
        confirmLabel="Mark as not run"
        cancelLabel="Go back"
        isLoading={isCancelling}
      />
    </li>
  )
}

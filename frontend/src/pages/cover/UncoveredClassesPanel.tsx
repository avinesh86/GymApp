import React, { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { format } from 'date-fns'
import { AlertTriangle } from 'lucide-react'
import {
  assignInstructor, cancelEvent, listUncoveredClasses, type UncoveredClasses,
} from '../../api/timetable'
import type { TimetableEvent } from '../../types'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { errorDetail } from '../../lib/apiError'
import { parseDateOnly } from '../../lib/gymTime'

/** Under 'timetable-events' so any change to a class refreshes it too. */
export const UNCOVERED_KEY = ['timetable-events', 'uncovered']

/** Shown before "Show all", so a long list doesn't bury the board below it. */
const SHOWN_AT_FIRST = 5

/**
 * Finished classes nobody is confirmed as having taught.
 *
 * They stay off every invoice until a manager says who taught, so the
 * instructor who was away isn't paid for them.
 */
export function UncoveredClassesPanel() {
  const { data, isError, refetch } = useQuery({ queryKey: UNCOVERED_KEY, queryFn: listUncoveredClasses })
  const [showAll, setShowAll] = useState(false)
  const [settledSome, setSettledSome] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const list = useRef<HTMLUListElement>(null)

  // "Show more" goes once pressed, so focus moves on to the first row it added.
  useEffect(() => {
    if (showAll) list.current?.querySelectorAll('select')[SHOWN_AT_FIRST]?.focus()
  }, [showAll])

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
        ref={(el) => el?.focus()}
        tabIndex={-1}
        role="status"
        className="mb-8 rounded-xl border border-green-200 bg-green-50 px-4 py-3 text-sm text-green-800 focus:outline-none"
      >
        Every finished class now has a confirmed instructor.
      </p>
    )
  }
  const rows = showAll ? data.results : data.results.slice(0, SHOWN_AT_FIRST)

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
      {rows.length < data.results.length && (
        <div className="border-t border-gray-100 px-4 py-2">
          <Button size="sm" variant="secondary" className="min-h-[44px]" onClick={() => setShowAll(true)}>
            Show {data.results.length - rows.length} more
          </Button>
        </div>
      )}
      {showAll && data.count > data.results.length && (
        <p className="border-t border-gray-100 px-4 py-2 text-xs text-gray-500">
          Showing the latest {data.results.length}. Older ones appear as you settle these.
        </p>
      )}
    </section>
  )
}

interface UncoveredRowProps {
  event: TimetableEvent
  teachers: UncoveredClasses['teachers']
  onSettled: () => void
}

function UncoveredRow({ event, teachers, onSettled }: UncoveredRowProps) {
  const queryClient = useQueryClient()
  const [taughtBy, setTaughtBy] = useState('')
  const [confirmingNotRun, setConfirmingNotRun] = useState(false)
  const label = `${event.class_type_name}, ${format(parseDateOnly(event.date), 'EEE d MMM')} at ${event.start_time}`

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
    queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
    queryClient.invalidateQueries({ queryKey: ['attendance'] })
  }

  const { mutate: confirmTeacher, isPending: isConfirming } = useMutation({
    mutationFn: () => assignInstructor(event.id, Number(taughtBy)),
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
  const others = teachers.filter((s) => s.id !== event.instructor)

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
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <select
          aria-label={`Who taught ${label}?`}
          value={taughtBy}
          disabled={isSaving}
          onChange={(e) => setTaughtBy(e.target.value)}
          className="w-full rounded-lg border border-gray-300 bg-white min-h-[44px] px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-cyan-500 disabled:opacity-50 sm:w-56"
        >
          <option value="">Who taught it?</option>
          {others.map((s) => <option key={s.id} value={s.id}>{s.name}{s.active ? '' : ' (inactive)'}</option>)}
          {event.instructor && (
            <option value={event.instructor}>{event.instructor_name} (taught it after all)</option>
          )}
        </select>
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

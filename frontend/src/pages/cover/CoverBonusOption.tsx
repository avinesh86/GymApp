import React from 'react'

interface CoverBonusOptionProps {
  amount: string | number
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  /** They took the class on beforehand, so there is nothing to choose. */
  isEarned?: boolean
  /** Which class it is for, when several are on screen. */
  classLabel?: string
}

/**
 * Lets a manager add the cover bonus for a class that has already finished.
 * It isn't added by itself then: the bonus is for taking a class on beforehand.
 */
export function CoverBonusOption({ amount, checked, onChange, disabled, isEarned, classLabel }: CoverBonusOptionProps) {
  if (isEarned) {
    return <p className="py-2 text-sm text-gray-700">Their ${Number(amount).toFixed(2)} cover bonus is included.</p>
  }
  const text = `Add the $${Number(amount).toFixed(2)} cover bonus`
  return (
    <label className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm text-gray-700">
      <input
        type="checkbox"
        aria-label={classLabel ? `${text} for ${classLabel}` : undefined}
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4 rounded border-gray-300 text-cyan-600 focus:ring-cyan-500 disabled:opacity-50"
      />
      {text}
    </label>
  )
}

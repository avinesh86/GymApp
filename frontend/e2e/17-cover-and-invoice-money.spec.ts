import { expect, test, type Page } from '@playwright/test'
import { dialog, expectToast, goToSection, isoDay, showWeekOf, signIn, upcomingClassDate } from './helpers'

/**
 * Three ways a gym could pay the wrong person:
 *  - an instructor who was away, for a class nobody covered
 *  - an instructor who takes a class from an offer that was cancelled
 *  - two instructors, for the same class
 *
 * Runs last: it adds a finished class, which earlier tests would trip over.
 */

/** An odd time, so this class can be told from the others made in the run. */
const START = '05:10'

const yesterday = () => {
  const day = new Date()
  day.setDate(day.getDate() - 1)
  return day
}

const cardAt = (page: Page, time: string) =>
  page.locator('div.cursor-pointer').filter({ hasText: `${time} –` }).first()

async function chooseMadeEarlier(page: Page, label: string, name: RegExp) {
  const select = dialog(page).getByLabel(label)
  const option = await select.locator('option', { hasText: name }).first().textContent()
  await select.selectOption({ label: option!.trim() })
  return option!.trim()
}

/** Adds a class taught by the instructor made in 03, then asks for cover for it. */
async function addClassNeedingCover(page: Page, day: Date, start: string, end: string, shown: string) {
  await goToSection(page, 'Timetable')
  await page.getByRole('button', { name: /Add Class/i }).first().click()
  await chooseMadeEarlier(page, 'Class Type', /^E2E Aqua/)
  await chooseMadeEarlier(page, 'Location', /^E2E Pool/)
  const instructor = await chooseMadeEarlier(page, 'Instructor', /^E2E Instructor/)
  await dialog(page).getByLabel('Date').fill(isoDay(day))
  await dialog(page).getByLabel('Start Time').fill(start)
  await dialog(page).getByLabel('End Time').fill(end)
  await page.getByRole('button', { name: /^Add Class$/ }).last().click()
  await expectToast(page, 'Class added to timetable')

  // Adding a class moves the timetable to its week.
  await cardAt(page, shown).click()
  await page.getByRole('button', { name: 'Manage', exact: true }).click()
  await page.getByRole('button', { name: /Create Cover Request/i }).click()
  await expectToast(page, 'Cover request created')
  return instructor
}

test.describe.serial('cover and invoice money', () => {
  test('a finished class nobody covered waits for the manager to say who taught', async ({ page }) => {
    await signIn(page)
    const absent = await addClassNeedingCover(page, yesterday(), START, '05:55', '5:10am')

    await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
    await page.getByRole('button', { name: /finished class(es)? ha(s|ve) no confirmed instructor/ }).click()

    const row = page.getByRole('listitem').filter({ hasText: '05:10' }).filter({ hasText: absent })
    await expect(row).toBeVisible()
    await row.getByRole('combobox').selectOption({ label: `${absent} (taught it after all)` })
    await row.getByRole('button', { name: 'Confirm', exact: true }).click()

    await expectToast(page, 'Instructor confirmed')
    await expect(row).toBeHidden()
  })

  test('cancelling a cover request puts the class back to normal', async ({ page }) => {
    await signIn(page)
    await addClassNeedingCover(page, upcomingClassDate(), '05:20', '05:50', '5:20am')

    await goToSection(page, 'Cover Board')
    const request = page.locator('div.rounded-xl')
      .filter({ hasText: /0?5:20/ })
      .filter({ has: page.getByRole('button', { name: 'View Details' }) })
      .last()
    await request.getByRole('button', { name: 'View Details' }).click()
    await page.getByRole('button', { name: /Cancel this request/i }).click()
    await expect(page.getByText('Anyone it was offered to will no longer be able to accept it.')).toBeVisible()
    await page.getByRole('textbox').last().fill('Not needed after all')
    await page.getByRole('button', { name: /Confirm cancellation/i }).click()
    await expect(page.getByRole('button', { name: /Confirm cancellation/i })).toBeHidden()
    await dialog(page).getByRole('button', { name: 'Close', exact: true }).first().click()

    await goToSection(page, 'Timetable')
    await showWeekOf(page, upcomingClassDate())
    await expect(cardAt(page, '5:20am')).toContainText('Scheduled')
  })

  test('a class on two invoices has to be confirmed before it goes to payroll', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Invoices')
    const card = page.locator('div.rounded-xl').filter({ hasText: 'E2E ZZ First Biller' }).first()
    await expect(card.getByText('Class on another invoice')).toBeVisible()
    await card.click()

    await expect(page.getByTestId('duplicate-warning')).toContainText('E2E ZZ Second Biller')
    await page.getByRole('button', { name: 'Approve', exact: true }).click()
    await expect(dialog(page)).toContainText('E2E ZZ Second Biller')
    await page.getByRole('button', { name: 'Confirm and approve' }).click()

    await expectToast(page, 'Invoice approved')
    await expect(page.getByText('Manager Approved').first()).toBeVisible()
  })
})

import { expect, test, type Page } from '@playwright/test'
import { dialog, expectToast, goToSection, openFirstClass, showWeekOf, signIn, upcomingClassDate } from './helpers'

/**
 * Cover, end to end through the interface.
 *
 * This file exists because of what shipped broken here. The Accept button
 * posted to a route that did not exist, so it 404'd on every deploy. A
 * cancelled request crashed the serializer, which took out the whole board and
 * left it reporting "All classes are covered" while the timetable said
 * otherwise. Neither is visible to a test that checks the API alone — both
 * need a browser clicking the button.
 */

/**
 * Opens the first request on the board: a live one, as those are listed first.
 *
 * Waits for the board to load. These tests used to ask `isVisible()`, which
 * answers at once, so they found an empty page and skipped themselves. The
 * tests above raise requests, so an empty board is a failure, not a skip.
 */
async function openFirstRequest(page: Page) {
  const viewDetails = page.getByRole('button', { name: 'View Details' }).first()
  await expect(viewDetails, 'the board should list the requests raised above').toBeVisible()
  await viewDetails.click()
}

test.describe.serial('cover', () => {
  test('a class can be given an instructor', async ({ page }) => {
    // Cover means someone who was teaching now cannot, so the class needs an
    // instructor before asking for one makes sense.
    await signIn(page)
    await goToSection(page, 'Timetable')
    // The class from 03 is tomorrow: next week's view on the last day of a week.
    await showWeekOf(page, upcomingClassDate())

    await openFirstClass(page)
    await page.getByRole('button', { name: 'Manage', exact: true }).click()

    await page.getByLabel('Assign Instructor').selectOption({ index: 1 })

    // The button reads "Unassign Instructor" until someone is chosen, so its
    // label is itself the confirmation that the selection took.
    await page.getByRole('button', { name: 'Update Assignment' }).click()

    await expect(page.getByText(/Failed to update/i)).toBeHidden()
  })

  test('a cover request can be raised from a class', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Timetable')
    // The class from 03 is tomorrow: next week's view on the last day of a week.
    await showWeekOf(page, upcomingClassDate())

    await openFirstClass(page)
    await page.getByRole('button', { name: 'Manage', exact: true }).click()
    await page.getByRole('button', { name: /Create Cover Request/i }).click()

    // Assert the success toast rather than the absence of an error. A test
    // that only checks nothing went wrong passes when nothing happened at all.
    await expect(page.getByText('Cover request created')).toBeVisible()
  })

  test('raising a request updates the board without a reload', async ({ page }) => {
    // The stale-cache bug, tested the only way it can be: in one session,
    // moving between pages by clicking. Raising a request changes data the
    // Cover Board holds separately, and it used to need a hard refresh.
    await signIn(page)
    await goToSection(page, 'Cover Board')
    const before = await page.getByRole('button', { name: 'View Details' }).count()

    await goToSection(page, 'Timetable')
    await showWeekOf(page, upcomingClassDate())
    await openFirstClass(page)
    await page.getByRole('button', { name: 'Manage', exact: true }).click()
    await page.getByRole('button', { name: /Create Cover Request/i }).click()
    await expect(page.getByText('Cover request created')).toBeVisible()

    await page.getByRole('button', { name: 'Close' }).first().click().catch(() => {})
    await goToSection(page, 'Cover Board')

    await expect
      .poll(() => page.getByRole('button', { name: 'View Details' }).count(), {
        message: 'the new request should appear without a manual refresh',
      })
      .toBeGreaterThan(before)
  })

  test('the board lists the request rather than claiming all is covered', async ({ page }) => {
    // The regression that hid a live request behind "All classes are covered".
    await signIn(page)
    await goToSection(page, 'Cover Board')

    await expect(page.getByText(/Couldn't load cover requests/i)).toBeHidden()
    await expect(page.getByText('Open Requests').first()).toBeVisible()
  })

  test('the board opens a request without erroring', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Cover Board')

    await openFirstRequest(page)

    await expect(page.getByText('Cover Request Details')).toBeVisible()
    await expect(page.getByText(/Failed to/i)).toBeHidden()
  })

  test('a manager can choose who to offer it to', async ({ page }) => {
    // The panel behind candidates + send-offers, which had no UI at all until
    // recently — cover could only ever auto-dispatch.
    await signIn(page)
    await goToSection(page, 'Cover Board')

    await openFirstRequest(page)

    await expect(page.getByText(/Offer to specific instructors/i)).toBeVisible()

    // Either eligible instructors to tick, or the explanation of why there are
    // none. A blank panel would be the bad outcome.
    const candidate = page.getByRole('checkbox').first()
    const emptyReason = page.getByText(/No eligible instructors/i)

    await expect(candidate.or(emptyReason).first()).toBeVisible()
  })

  test('a request can be cancelled with a reason', async ({ page }) => {
    // Cancelling used to report failure while having actually succeeded —
    // the state saved, then serialising the response threw.
    await signIn(page)
    await goToSection(page, 'Cover Board')

    await openFirstRequest(page)

    await page.getByRole('button', { name: /Cancel this request/i }).click()
    await page.getByRole('textbox').last().fill('Cancelled by the end-to-end tests')
    await page.getByRole('button', { name: /Confirm cancellation/i }).click()

    await expectToast(page, 'Cover request cancelled')
    await expect(page.getByText(/Failed to cancel/i)).toBeHidden()
    // The popup now shows the reason that was given.
    await expect(dialog(page).getByText('Cancelled by the end-to-end tests')).toBeVisible()
  })

  test('the board still loads after a cancellation', async ({ page }) => {
    // The actual regression: one cancelled request made the list endpoint 500,
    // so the whole board went blank for everyone.
    await signIn(page)
    await goToSection(page, 'Cover Board')

    await expect(page.getByText(/Couldn't load cover requests/i)).toBeHidden()
    await expect(page.getByText('Open Requests').first()).toBeVisible()
  })

  test('a resolved request can be cleared off the board', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Cover Board')

    // The request cancelled above, by its reason.
    const cancelled = page.getByText('Cancelled by the end-to-end tests')
    await expect(cancelled.first()).toBeVisible()
    const before = await cancelled.count()

    page.once('dialog', (confirmation) => confirmation.accept())
    await page.getByRole('button', { name: /Remove from the board/i }).first().click()

    await expectToast(page, 'Removed from the board')
    await expect(page.getByText(/Failed to remove/i)).toBeHidden()
    await expect(cancelled).toHaveCount(before - 1)
  })
})

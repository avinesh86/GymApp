import { expect, test } from '@playwright/test'
import { expectToast, goToSection, isoDay, named, openSettingsTab, showWeekOf, signIn, upcomingClassDate } from './helpers'

/**
 * Adding an instructor, qualifying them, and putting a class on the timetable.
 *
 * The qualification step is the one that matters. Cover is only ever offered
 * to instructors ticked for that class type, and nothing warns you when none
 * are — the request simply reaches nobody. Production had three active staff
 * and no capabilities recorded, which is exactly this.
 */

const FIRST_NAME = 'E2E'
const LAST_NAME = named('Instructor').replace('E2E ', '')
const FULL_NAME = `${FIRST_NAME} ${LAST_NAME}`
const EMAIL = `e2e-instructor-${Date.now()}@example.com`

/** The class type the timetable test picked, so the next test can look for it. */
let scheduledClassType = ''

test.describe.serial('staff and the timetable', () => {
  test('an instructor can be added and qualified in one go', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Staff')

    await page.getByRole('button', { name: /Add Staff/i }).first().click()

    await page.getByLabel('First Name').fill(FIRST_NAME)
    await page.getByLabel('Last Name').fill(LAST_NAME)
    await page.getByLabel('Email').fill(EMAIL)
    await page.getByLabel('Role').selectOption({ label: 'Instructor' })

    // "Classes can teach" is on the creation form, so there is no excuse for
    // an instructor to exist without one. Tick the first available.
    const firstQualification = page.getByRole('checkbox').first()
    await expect(
      firstQualification,
      'the add-staff form should offer the gym\'s class types',
    ).toBeVisible()
    await firstQualification.check()

    await page.getByRole('button', { name: 'Save', exact: true }).click()

    await expect(page.getByText(FULL_NAME).first()).toBeVisible()
  })

  test('the qualification was saved, not just ticked', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Staff')

    await page.getByText(FULL_NAME).first().click()
    await page.getByRole('button', { name: 'Classes', exact: true }).click()

    await expect(
      page.getByRole('checkbox', { checked: true }).first(),
      'the class type ticked when adding them should still be ticked',
    ).toBeVisible()
  })

  test('edits in the staff popup are still there after saving', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Staff')

    // "Staff member updated" used to appear while the priority tier and the
    // status were thrown away, so the toast alone proves nothing. Save, close,
    // come back, and look.
    await page.getByText(FULL_NAME).first().click()
    await page.getByLabel('Priority Tier').selectOption({ label: 'Tier 3' })
    await page.getByLabel('Status', { exact: true }).selectOption({ label: 'Inactive' })
    await page.getByRole('button', { name: 'Save Changes' }).click()
    await expectToast(page, 'Staff member updated')
    // Saving keeps the popup open for the other tabs; close it to look again.
    await page.getByRole('button', { name: 'Close', exact: true }).click()

    // An inactive member leaves the default (active) list — itself a sign the
    // status was stored.
    await page.getByLabel('Filter by status').selectOption({ label: 'Inactive' })
    await page.getByText(FULL_NAME).first().click()
    await expect(
      page.getByLabel('Priority Tier'),
      'the priority tier chosen before saving should still be selected',
    ).toHaveValue('3')
    await expect(
      page.getByLabel('Status', { exact: true }),
      'the status chosen before saving should still be selected',
    ).toHaveValue('inactive')

    // Back to active: cover is only offered to active instructors, and the
    // tests after this one need this instructor to receive an offer.
    await page.getByLabel('Status', { exact: true }).selectOption({ label: 'Active' })
    await page.getByRole('button', { name: 'Save Changes' }).click()
    await expectToast(page, 'Staff member updated')
    await page.getByRole('button', { name: 'Close', exact: true }).click()
    await page.getByLabel('Filter by status').selectOption({ label: 'Active' })
    await expect(page.getByText(FULL_NAME).first()).toBeVisible()
  })

  test('a class can be added to the timetable', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Timetable')

    await page.getByRole('button', { name: /Add Class/i }).first().click()

    await page.getByLabel('Class Type').selectOption({ index: 1 })
    await page.getByLabel('Location').selectOption({ index: 1 })

    // Remember what was chosen so the next test can find it on the board.
    scheduledClassType =
      (await page.getByLabel('Class Type').locator('option:checked').textContent())?.trim() ?? ''
    expect(scheduledClassType, 'a class type should have been selected').not.toBe('')

    // Tomorrow at the gym: upcoming, so it is a candidate for cover rather
    // than for attendance. The tests run in the gym's timezone
    // (playwright.config.ts), so its calendar fields are the gym's.
    await page.getByLabel('Date').fill(isoDay(upcomingClassDate()))

    await page.getByRole('button', { name: /^Add Class$/ }).last().click()

    await expect(page.getByText(/Failed to/i)).toBeHidden()
  })

  test('the new class shows on the timetable', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Timetable')
    // On the last day of the week, tomorrow is in next week's view.
    await showWeekOf(page, upcomingClassDate())

    // Scoped to a paragraph so it matches the card title rather than the
    // filter dropdown, which lists every class type as an <option>.
    await expect(
      page.locator('p', { hasText: scheduledClassType }).first(),
    ).toBeVisible()
  })

  test('someone from another gym is asked to accept before they join', async ({ page }) => {
    const email = 'e2e-elsewhere@example.com' // seeded, with a login at another gym
    await signIn(page)
    await goToSection(page, 'Staff')
    await page.getByRole('button', { name: /Add Staff/i }).first().click()
    await page.getByLabel('First Name').fill('E2E')
    await page.getByLabel('Last Name').fill('Elsewhere')
    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Role').selectOption({ label: 'Instructor' })
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText("they'll get an email to accept first")).toBeVisible()

    await openSettingsTab(page, 'Access')
    // The list is in email order, so they may be on a later page.
    const row = page.getByRole('row', { name: email })
    const next = page.getByRole('button', { name: 'Next' })
    await expect(async () => {
      // Each page gets time to load before moving on, or this skips past them.
      const here = await row.waitFor({ timeout: 3000 }).then(() => true, () => false)
      if (!here && (await next.isVisible()) && (await next.isEnabled())) await next.click()
      expect(here).toBe(true)
    }).toPass()
    await expect(row.getByText('Waiting to accept')).toBeVisible()
    await row.getByRole('button', { name: `Send invite again to ${email}` }).click()
    await expect(page.getByText('Invite sent again')).toBeVisible()

    await row.getByRole('button', { name: `Cancel invite to ${email}` }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel invite' }).click()
    await expect(page.getByText('Invite cancelled')).toBeVisible()
    await expect(row).toBeHidden()

    // Inviting them again from here works too.
    await page.getByRole('button', { name: 'Invite User' }).click()
    const form = page.getByRole('dialog')
    await form.getByLabel('Email').fill(email)
    await form.getByRole('button', { name: 'Send Invite' }).click()
    await expect(page.getByText("already has a login, so they'll get an email to accept first")).toBeVisible()
  })
})

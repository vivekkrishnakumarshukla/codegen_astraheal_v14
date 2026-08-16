import { test } from '@playwright/test';
import { DemoqasitePage } from '../../pages/DemoqasitePage';

const demoqaBaseUrl = (process.env.BASE_URL || process.env.TEST_BASE_URL || 'https://demoqa.com').replace(/\/$/, '');
process.env.BASE_URL ||= demoqaBaseUrl;

test.describe('demoqasite', () => {
  test('TC_HOMEPAGE_001 Verify page loads successfully', async ({ page }) => {
    const demoqasitePage = new DemoqasitePage(page);

    await demoqasitePage.openHomePage();
    await demoqasitePage.verifyHomePageLoaded();
  });

  test('TC_HOMEPAGE_002 Verify title of the page', async ({ page }) => {
    const demoqasitePage = new DemoqasitePage(page);

    await demoqasitePage.openHomePage();
    await demoqasitePage.verifyPageTitle();
  });

  test('TC_HOMEPAGE_003 Verify main navigation links are visible', async ({ page }) => {
    const demoqasitePage = new DemoqasitePage(page);

    await demoqasitePage.openHomePage();
    await demoqasitePage.verifyMainNavigationLinksVisible();
  });

  test('TC_HOMEPAGE_004 Verify Elements link works', async ({ page }) => {
    const demoqasitePage = new DemoqasitePage(page);

    await demoqasitePage.openHomePage();
    await demoqasitePage.openElementsSection();
  });

  test('TC_HOMEPAGE_005 Verify Forms link works', async ({ page }) => {
    const demoqasitePage = new DemoqasitePage(page);

    await demoqasitePage.openHomePage();
    await demoqasitePage.openFormsSection();
  });
});

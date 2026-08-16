import type { Page } from '@playwright/test';
import { expect } from '@playwright/test';
import { BasePage } from './BasePage';
import { DemoqasitePageObjects } from '../pageObjects/DemoqasitePage.objects';

export class DemoqasitePage extends BasePage {
  constructor(page: Page) {
    super(page);
  }

  async openHomePage(): Promise<void> {
    await this.goto('/');
  }

  async verifyHomePageLoaded(): Promise<void> {
    await this.verifyPageLoadedSuccessfully();
    await this.verifyMainNavigationLinksVisible();
  }

  async verifyPageTitle(): Promise<void> {
    await expect(this.page).toHaveTitle(/demoqa|demosite/i);
  }

  async verifyMainNavigationLinksVisible(): Promise<void> {
    await this.getSmartLocator(DemoqasitePageObjects.elementsCard).expectVisible();
    await this.getSmartLocator(DemoqasitePageObjects.formsCard).expectVisible();
    await this.getSmartLocator(DemoqasitePageObjects.alertsCard).expectVisible();
    await this.getSmartLocator(DemoqasitePageObjects.widgetsCard).expectVisible();
    await this.getSmartLocator(DemoqasitePageObjects.interactionsCard).expectVisible();
    await this.getSmartLocator(DemoqasitePageObjects.bookStoreApplicationCard).expectVisible();
  }

  async openElementsSection(): Promise<void> {
    const elementsCard = await this.getSmartLocator(DemoqasitePageObjects.elementsCard).firstReachable();
    await this.clickAndVerifyNavigation(elementsCard, '/elements');
  }

  async openFormsSection(): Promise<void> {
    const formsCard = await this.getSmartLocator(DemoqasitePageObjects.formsCard).firstReachable();
    await this.clickAndVerifyNavigation(formsCard, '/forms');
  }
}

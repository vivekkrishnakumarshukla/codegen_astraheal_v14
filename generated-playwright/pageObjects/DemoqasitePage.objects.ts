import type { LocatorDefinition } from '../utils/locatorFactory';

export const DemoqasitePageObjects = {
  elementsCard: { strategy: 'text', value: 'Elements', description: 'Elements card' },
  formsCard: { strategy: 'text', value: 'Forms', description: 'Forms card' },
  alertsCard: { strategy: 'text', value: 'Alerts, Frame & Windows', description: 'Alerts, Frame & Windows card' },
  widgetsCard: { strategy: 'text', value: 'Widgets', description: 'Widgets card' },
  interactionsCard: { strategy: 'text', value: 'Interactions', description: 'Interactions card' },
  bookStoreApplicationCard: { strategy: 'text', value: 'Book Store Application', description: 'Book Store Application card' },
} satisfies Record<string, LocatorDefinition>;

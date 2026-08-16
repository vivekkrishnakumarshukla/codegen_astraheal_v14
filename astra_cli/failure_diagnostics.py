from __future__ import annotations

import re
from typing import Any


def _collect_text(value: Any, out: list[str]) -> None:
    if isinstance(value, dict):
        for key in ("stderr", "stdout", "error", "reason", "first_error", "plain_english_reason"):
            text = str(value.get(key) or "").strip()
            if text:
                out.append(text)
        for nested in value.values():
            if isinstance(nested, (dict, list)):
                _collect_text(nested, out)
    elif isinstance(value, list):
        for item in value:
            _collect_text(item, out)


def _first_locator(text: str) -> str:
    patterns = [
        r"(getByRole\([^\n]+\))", r"(getByTestId\([^\n]+\))", r"(getByLabel\([^\n]+\))",
        r"(getByPlaceholder\([^\n]+\))", r"(locator\([^\n]+\))",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1)[:260]
    return ""


def classify_execution_failure(execution: dict[str, Any]) -> dict[str, Any]:
    """Convert verbose Playwright/Cucumber failures into one operator-friendly reason."""
    chunks: list[str] = []
    _collect_text(execution, chunks)
    text = "\n".join(chunks)
    low = text.lower()
    locator = _first_locator(text)

    category = "unknown"
    reason = "The generated test failed during execution. Open the Playwright report for the exact failing step."
    fix = "Review the failing step and the generated page method."
    locator_related = False

    strict = re.search(r"strict mode violation|resolved to\s+\d+\s+elements|matched\s+\d+\s+elements", low)
    if strict:
        category, locator_related = "locator_not_unique", True
        count_match = re.search(r"(?:resolved to|matched)\s+(\d+)\s+elements", low)
        count = count_match.group(1) if count_match else "multiple"
        reason = f"The locator is not unique; it matched {count} elements instead of one."
        fix = "Use a stronger semantic locator or scope it to the correct row/card/dialog using a stable parent, role, text, or test id."
    elif "element is not attached" in low or "element was detached" in low:
        category, locator_related = "dom_rerender", True
        reason = "The page re-rendered and replaced the element before the action completed."
        fix = "Use a Playwright Locator instead of a cached element and let Playwright re-resolve it immediately before the action."
    elif "intercepts pointer events" in low or "receives events" in low or "another element" in low and "click" in low:
        category, locator_related = "element_obscured", True
        reason = "The intended element exists, but another overlay or element is blocking the action."
        fix = "Wait for/dismiss the overlay and use the verified locator after Playwright actionability checks pass."
    elif "not enabled" in low or "element is disabled" in low:
        category, locator_related = "element_disabled", True
        reason = "The intended element was found but was still disabled when the test tried to use it."
        fix = "Wait for the business condition that enables the control instead of forcing the action."
    elif "not visible" in low or "to be visible" in low and ("received" in low or "timeout" in low):
        category, locator_related = "element_not_visible", True
        reason = "The locator found no usable visible element at the required step."
        fix = "Re-ground the target after scrolling/lazy loading and verify visibility before saving the locator."
    elif ("timeout" in low and ("locator" in low or "waiting for" in low)) or "waiting for locator" in low:
        category, locator_related = "locator_timeout", True
        reason = "The generated locator did not become available/actionable before the Playwright timeout."
        fix = "Verify the current route/state, scroll/lazy-load the page, then choose a locator proven against the live DOM."
    elif "expect(" in low or "expect." in low or "expected:" in low and "received:" in low:
        category = "assertion_mismatch"
        reason = "The browser action completed, but the expected result did not match the actual page state."
        fix = "Check whether the functional testcase expectation or the generated assertion targets the correct UI state."
    elif "navigation timeout" in low or "page.goto" in low and "timeout" in low:
        category = "navigation_timeout"
        reason = "The application did not finish the required navigation within the configured timeout."
        fix = "Check the route, authentication state, network availability, and whether the test is waiting for the correct navigation condition."
    elif "test.describe()" in text and "did not expect" in low:
        category = "playwright_runtime_conflict"
        reason = "The spec and CLI are using different Playwright Test runtime instances."
        fix = "Use the framework's canonical test import and keep one compatible @playwright/test/playwright dependency tree."
    elif "cannot find module" in low:
        category = "module_resolution"
        reason = "The generated test could not load one of its imports or framework aliases."
        fix = "Check the generated import path and the target framework's tsconfig/path-alias configuration."
    elif "no tests found" in low:
        category = "test_discovery"
        reason = "Playwright loaded the command but did not discover the generated testcase."
        fix = "Check the generated spec path/name and the framework's testDir/testMatch/project configuration."

    if locator:
        reason += f" Failing locator: {locator}."

    return {
        "category": category,
        "locator_related": locator_related,
        "simple_reason": reason,
        "suggested_fix": fix,
        "failing_locator": locator,
    }

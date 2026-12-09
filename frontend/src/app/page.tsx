"use client";

import { CommandCenter } from "@/components/CommandCenter";

/**
 * The landing page is the AI command center: ask a question, see the alert board it is grounded in.
 * The operational stat board lives at /dashboard and is linked from the sidebar.
 */
export default function HomePage() {
  return <CommandCenter />;
}

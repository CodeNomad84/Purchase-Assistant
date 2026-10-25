import type { Metadata } from "next";
import "./globals.css";
import { AppShell } from "@/components/AppShell";
import { UserProvider } from "@/lib/user";
import { messages } from "@/lib/messages";

export const metadata: Metadata = {
  title: messages.app.title,
  description: messages.app.tagline,
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" dir="ltr">
      <body>
        <UserProvider>
          <AppShell>{children}</AppShell>
        </UserProvider>
      </body>
    </html>
  );
}

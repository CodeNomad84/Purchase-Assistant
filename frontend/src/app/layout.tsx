import type { Metadata } from "next";
import "./globals.css";
import { AppShell } from "@/components/AppShell";
import { UserProvider } from "@/lib/user";
import { I18nProvider } from "@/lib/i18n";
import { DEFAULT_LOCALE, directionFor } from "@/lib/locale";
import { messages } from "@/lib/messages";

export const metadata: Metadata = {
  title: messages.app.title,
  description: messages.app.tagline,
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang={DEFAULT_LOCALE} dir={directionFor(DEFAULT_LOCALE)} suppressHydrationWarning>
      <body>
        <UserProvider>
          <I18nProvider>
            <AppShell>{children}</AppShell>
          </I18nProvider>
        </UserProvider>
      </body>
    </html>
  );
}

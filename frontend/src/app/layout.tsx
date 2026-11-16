import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";
import { AppShell } from "@/components/AppShell";
import { UserProvider } from "@/lib/user";
import { I18nProvider } from "@/lib/i18n";
import { DEFAULT_LOCALE, directionFor } from "@/lib/locale";
import { messages } from "@/lib/messages";

// The same SIL OFL font bundled for generated documents; keeping it local avoids a build-time
// network dependency and gives Persian and Latin text consistent shaping and line height.
const vazirmatn = localFont({
  src: [
    { path: "./fonts/Vazirmatn-Regular.ttf", weight: "400", style: "normal" },
    { path: "./fonts/Vazirmatn-Bold.ttf", weight: "700", style: "normal" },
  ],
  variable: "--font-vazirmatn",
  display: "swap",
});

export const metadata: Metadata = {
  title: messages.app.title,
  description: messages.app.tagline,
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html
      lang={DEFAULT_LOCALE}
      dir={directionFor(DEFAULT_LOCALE)}
      className={vazirmatn.variable}
      suppressHydrationWarning
    >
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

import type { Metadata } from "next";
import "./style.css";

export const metadata: Metadata = {
  title: "Datasheet Parser",
  description: "Engineering datasheet extraction and review",
};

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}

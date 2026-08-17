import "./globals.css";

export const metadata = {
  title: "DFI Mandate Match",
  description:
    "Which development finance institutions can and would plausibly finance a project — mandate rules from primary sources, evidence from public deal disclosures. Compiled by RCFH Advisory.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}

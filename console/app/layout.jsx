import "./style.css";
export const metadata = {
  title: "Custodian · Accounts payable",
  description: "Governed accounts payable workspace",
};
export default function Layout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}

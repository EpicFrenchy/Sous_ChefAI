import { TopBar } from "../ui/TopBar";

export function Placeholder({ title }: { title: string }) {
  return (
    <>
      <TopBar />
      <main id="main" className="page"><h1>{title}</h1><p className="muted">Coming in a later milestone.</p></main>
    </>
  );
}

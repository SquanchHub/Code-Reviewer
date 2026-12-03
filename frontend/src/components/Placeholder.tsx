import Card from "./Card.tsx";

interface PlaceholderProps {
  screen: number;
  title: string;
}

// Stand-in until each screen's own MR lands (workplan §5).
export default function Placeholder({ screen, title }: PlaceholderProps) {
  return (
    <>
      <h1 className="page-title">{title}</h1>
      <Card>
        <p className="muted">Screen {screen}: placeholder. See docs/mockups/ for the design.</p>
      </Card>
    </>
  );
}

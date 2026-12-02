interface PlaceholderProps {
  screen: number;
  title: string;
}

// Stand-in until each screen's own MR lands (workplan §5).
export default function Placeholder({ screen, title }: PlaceholderProps) {
  return (
    <main>
      <h1>{title}</h1>
      <p>Screen {screen}: placeholder. See docs/mockups/ for the design.</p>
    </main>
  );
}

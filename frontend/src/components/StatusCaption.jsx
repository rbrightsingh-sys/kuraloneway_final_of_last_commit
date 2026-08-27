const COPY = {
  ready: {
    title: "உங்கள் கருத்தை குரலில் பதிவு செய்யுங்கள்.",
    subtitle: "30 வினாடிகள் வரை. கேட்கிறோம்.",
  },
  recording: {
    title: "பதிவு..",
    subtitle: "முடிக்க சதுரத்தைத் தட்டவும்.",
  },
};

export default function StatusCaption({ state }) {
  const { title, subtitle } = COPY[state] ?? COPY.ready;

  return (
    <div className="mobile-status mt-5 px-4 text-center animate-fade-up">
      <p className="font-display text-lg font-bold leading-snug text-ink">
        {title}
      </p>
      <p className="mt-1 text-[11px] font-bold leading-tight text-ink/55">
        {subtitle}
      </p>
    </div>
  );
}


import TimerRing from "./TimerRing.jsx";
const MicIcon = ({ className }) => (
  <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
    <path
      d="M12 15a3.5 3.5 0 0 0 3.5-3.5v-5a3.5 3.5 0 0 0-7 0v5A3.5 3.5 0 0 0 12 15Z"
      fill="currentColor"
    />
    <path
      d="M6 11a1 1 0 1 0-2 0 8 8 0 0 0 7 7.94V21H9a1 1 0 1 0 0 2h6a1 1 0 1 0 0-2h-2v-2.06A8 8 0 0 0 20 11a1 1 0 1 0-2 0 6 6 0 0 1-12 0Z"
      fill="currentColor"
    />
  </svg>
);

const StopIcon = ({ className }) => (
  <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
    <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
  </svg>
);

function getInitials(name) {
  if (!name) return "?";
  return name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0].toUpperCase())
    .join("");
}

/**
 * Small card identifying which client this feedback is being collected for.
 * Sits directly above the record button so the person knows exactly who
 * they're speaking to before they hit record.
 */
function ClientInfoCard({ client }) {
  if (!client) return null;
  const { name, description, logoUrl } = client;

  return (
    // <div className="mobile-client-card mb-5 flex w-full items-center gap-3 rounded-[24px] border border-transparent bg-transparent p-0 text-left shadow-none md:mb-8 md:max-w-sm
    //  md:items-start md:gap-3.5 md:border-mist
    //   md:bg-white md:p-4 md:shadow-card md:animate-fade-up">
    //   {logoUrl ? (
    //     <img
    //       src={logoUrl}
    //       alt=""
    //       aria-hidden="true"
    //       className="h-11 w-11 shrink-0 rounded-full object-cover ring-1 ring-mist md:ring-mist"
    //     />
    //   ) : (
    //     <div
    //       className="mobile-client-logo flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-harbor/10 font-display text-sm font-bold text-harbor"
    //       aria-hidden="true"
    //     >
    //       {getInitials(name)}
    //     </div>
    //   )}

    //   <div className="min-w-0 flex-1">
    //     <p className="mobile-client-name mt-0.5 font-display text-base font-bold text-ink md:truncate">
    //       {name}
    //     </p>

    //     {description && (
    //       <p className="mobile-client-description mt-1 text-sm font-bold leading-relaxed text-ink/55 md:text-ink/55">
    //         {description}
    //       </p>
    //     )}
    //   </div>
    // </div>
<div className="mb-8 flex w-full max-w-sm items-start gap-3.5 p-0 text-left animate-fade-up">
  {logoUrl ? (
    <img
      src={logoUrl}
      alt=""
      aria-hidden="true"
      className="h-11 w-11 shrink-0 rounded-full object-cover ring-1 ring-white/50"
    />
  ) : (
    <div
      className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-white/10 font-display text-sm font-bold text-white"
      aria-hidden="true"
    >
      {getInitials(name)}
    </div>
  )}

  <div className="min-w-0">
    <p className="mt-0.5 font-display text-base font-bold text-white">
      {name}
    </p>

    {description && (
      <p className="mt-1 text-sm font-bold leading-relaxed text-white/80">
        {description}
      </p>
    )}
  </div>
</div>



  );
}
export default function RecordButton({
  isRecording,
  secondsLeft,
  onClick,
  disabled,
  client,
}) {
  return (
    <div className="flex flex-col items-center">
      {!isRecording && (
        <div className="block w-full md:hidden">
          <ClientInfoCard client={client} />
        </div>
      )}

      <div className="mobile-mic-stage relative flex h-56 w-56 items-center justify-center">
        {isRecording && (
          <>
            <span className="absolute inset-0 rounded-full bg-signal/40 animate-ripple" />
            <span className="absolute inset-0 rounded-full bg-signal/30 animate-ripple-slow" />
          </>
        )}

        <button
          type="button"
          onClick={onClick}
          disabled={disabled}
          aria-label={
            isRecording
              ? "Stop recording"
              : "Start recording your feedback"
          }
          className={`mobile-mic-button relative flex h-44 w-44 items-center justify-center rounded-full shadow-card transition-all duration-300 ease-out focus-visible:outline-offset-4 disabled:cursor-not-allowed disabled:opacity-60 ${
            isRecording
              ? "bg-harbor scale-105"
              : "bg-signal hover:bg-signal-dark hover:scale-[1.03] active:scale-95"
          }`}
        >
          {isRecording ? (
            <>
              <TimerRing secondsLeft={secondsLeft} size={176} />
              <StopIcon className="h-9 w-9 text-white" />
            </>
          ) : (
            <MicIcon className="h-14 w-14 text-white" />
          )}
        </button>
      </div>
    </div>
  );
}
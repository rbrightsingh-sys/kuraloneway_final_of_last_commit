// // import { Keyboard, Mic } from "lucide-react";

// export default function TextFallbackToggle({ mode, onToggle }) {
//   return (
//     <button
//       type="button"
//       onClick={onToggle}
//       className="mt-10 flex w-full max-w-[420px] items-center justify-center rounded-full p-2 text-ink/45 transition hover:text-ink/70"
//       aria-label={mode === "voice" ? "Prefer to type" : "Prefer to speak instead"}
//     >
//       {mode === "voice" ? (
//         <Keyboard className="h-14 w-14 sm:h-11 sm:w-11" strokeWidth={1.75} />
//       ) : (
//         <Mic className="h-14 w-14 sm:h-11 sm:w-11" strokeWidth={1.75} />
//       )}
//     </button>
//   );
// }



// // import { Keyboard, Mic } from "lucide-react";

// export default function TextFallbackToggle({ mode, onToggle }) {
//   return (
//     <button
//       type="button"
//       onClick={onToggle}
//       className="mt-10 flex w-full max-w-[420px] items-center justify-center rounded-full p-2 text-ink/45 transition hover:text-ink/70"
//       aria-label={mode === "voice" ? "Prefer to type" : "Prefer to speak instead"}
//     >
//       {mode === "voice" ? (
//         <Keyboard className="h-14 w-14 sm:h-11 sm:w-11" strokeWidth={1.75} />
//       ) : (
//         <Mic className="h-14 w-14 sm:h-11 sm:w-11" strokeWidth={1.75} />
//       )}
//     </button>
//   );
// }



import { Keyboard, Mic } from "lucide-react";

export default function TextFallbackToggle({ mode, onToggle }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="mobile-text-toggle mt-10 flex w-full max-w-[420px] items-center justify-center rounded-full p-2 text-ink/45 transition hover:text-ink/70"
      aria-label={mode === "voice" ? "Prefer to type" : "Prefer to speak instead"}
    >
      {mode === "voice" ? (
        <Keyboard
          className="h-auto w-[30vw] max-w-[420px] sm:w-24 sm:max-w-none"
          strokeWidth={1.25}
        />
      ) : (
        <Mic
          className="h-auto w-[30vw] max-w-[420px] sm:w-24 sm:max-w-none"
          strokeWidth={1.25}
        />
      )}
    </button>
  );
}
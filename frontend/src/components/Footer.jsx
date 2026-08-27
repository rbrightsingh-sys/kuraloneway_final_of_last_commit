// import Icon from './Icon'; // Update this path to match your project structure

// export default function Footer() {
//   return (
//     <footer className="pb-10 pt-16 text-center">
      
//        <div className="absolute left-4 md:left-8">
//         <span className="relative flex h-9 w-9 items-center justify-center rounded-full bg-signal/10 text-signal ring-1 ring-signal/30">
//           <Icon name="mic" className="w-4.5 h-4.5" />
//           <span className="absolute inset-0 rounded-full ring-1 ring-signal/40 animate-pulseRing" />
//         </span>
//       </div>
      
   
//     </footer>
//   );
// }


export default function Footer() {
  return (
    <footer className="relative pb-10 pt-16 text-center">
      <div className="absolute left-1/2 -translate-x-1/2 whitespace-nowrap">
      <span className="text-xs font-extrabold tracking-wide text-ink/55">
  Powered by kural.ai
</span>
      </div>
    </footer>
  );
}
// CorrectionLine.tsx
//
// The run-claim check's correction under the reply it follows (D5): one word with a dot, then
// the sentence, quiet and in ink (no state colour). The sentence is a text node with
// dir="auto", so a Hebrew one reads right to left.
export function CorrectionLine({ text }: { text: string }) {
  return (
    <p className="answer-correction" role="note" aria-label="Correction">
      <span className="answer-correction__dot" aria-hidden="true" />
      <b>Correction</b>
      <span dir="auto">{text}</span>
    </p>
  );
}

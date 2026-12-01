'use client';

const STEPS = [
  ['Read RFP', 'Reads every file you upload, keeping the RFP’s own section numbers and tables. When an addendum or Q&A changes something, the newest document wins.'],
  ['Requirements', 'The AI reads the whole RFP once and lists every requirement, the sections the RFP requires, the rules, the scoring, the pass/fail must-haves and the client’s own scope figures. Code checks every quote really is in the RFP.'],
  ['Bid decision', 'Each must-have is checked against the company library. Any “not met” means No-Go, any “no proof” means Hold. You decide.'],
  ['Plan', 'The outline is the RFP’s own. Code sets a word budget per section from the page limit, and suggests the team and references, with reasons. You can change people, hours and references, then approve.'],
  ['Write', 'The AI writes each section separately, seeing only that section’s requirements and material. It never types a hard fact; it leaves a blank for code to fill. Anything missing is marked [NEEDS: …].'],
  ['Facts', 'Code fills in every company fact, name, date, fee and reference from the records, and adds up the hours. Nothing is guessed.'],
  ['Check', 'Code checks structure, length, client focus and leftover notes. A separate AI evaluator grades every must-have requirement and must quote its proof. Weak sections are rewritten once.'],
  ['Proposal', 'You get a clean Word proposal for the client, and a to-do list for the team with every gap, owner and due date: the last 20% that needs people.'],
];

export function HelpModal({ onClose }: { onClose: () => void }) {
  return (
    <div className="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-2xl shadow-2xl max-w-2xl w-full max-h-[85vh] overflow-y-auto p-8" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between mb-4">
          <div>
            <h2 className="text-xl font-bold text-[#1A1A2E]">How it works</h2>
            <p className="text-sm text-gray-500 mt-1">The AI reads and writes. Code checks, counts and decides. People approve.</p>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <ol className="space-y-4">
          {STEPS.map(([title, text], i) => (
            <li key={title} className="flex gap-3">
              <span className="w-7 h-7 shrink-0 rounded-full bg-[#1B3A6B] text-white text-sm font-bold flex items-center justify-center">{i + 1}</span>
              <div>
                <p className="font-semibold text-sm text-gray-900">{title}</p>
                <p className="text-sm text-gray-600 leading-relaxed">{text}</p>
              </div>
            </li>
          ))}
        </ol>
        <p className="text-xs text-gray-400 mt-6">
          The run stops twice for your decisions: whether to bid, and the plan. You can leave the page while it works; it keeps going.
        </p>
      </div>
    </div>
  );
}

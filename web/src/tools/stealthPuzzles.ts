/**
 * Bundled fictional before/after pages for "Spot the Stealth Edit" daily puzzle.
 * 100% offline, zero network requests.
 */

export interface StealthPuzzle {
  id: string;
  title: string;
  category: string;
  siteLabel: string;
  originalClauses: string[];
  updatedClauses: string[];
  stealthIndex: number;
  explanation: string;
}

export const STEALTH_PUZZLES: readonly StealthPuzzle[] = [
  {
    id: "cloudbox-plan",
    title: "CloudBox Pro Storage Plan",
    category: "Pricing",
    siteLabel: "cloudbox.fictional/pricing",
    originalClauses: [
      "Updated 12 minutes ago · 418 people viewing this page.",
      "Pro includes 2 TB of encrypted file storage and automatic desktop sync.",
      "Annual billing renews at ₹3,999/year with a 30-day full refund guarantee.",
      "Files stay accessible offline on up to 5 personal devices.",
    ],
    updatedClauses: [
      "Updated 2 minutes ago · 512 people viewing this page.",
      "Pro includes 2 TB of encrypted file storage and automatic desktop sync.",
      "Annual billing renews at ₹5,499/year with a 7-day full refund guarantee.",
      "Files stay accessible offline on up to 5 personal devices.",
    ],
    stealthIndex: 2,
    explanation:
      "Renewal price jumped from ₹3,999 to ₹5,499 and the refund window shrank from 30 days to 7 days. Clause 1 was only live view-count noise.",
  },
  {
    id: "aerojet-baggage",
    title: "AeroJet Cabin Baggage Policy",
    category: "Travel",
    siteLabel: "aerojet.fictional/baggage",
    originalClauses: [
      "Last checked today · Popular route: BLR to SIN.",
      "Every Economy Lite ticket includes one 7 kg cabin bag plus one small laptop bag.",
      "Passengers may check in online up to 48 hours before departure.",
      "Oversized bags are tagged at the gate for a standard handling fee.",
    ],
    updatedClauses: [
      "Last checked 4 minutes ago · Popular route: BLR to SIN.",
      "Every Economy Lite ticket does not include a 7 kg cabin bag; only one under-seat bag is free.",
      "Passengers may check in online up to 48 hours before departure.",
      "Oversized bags are tagged at the gate for a standard handling fee.",
    ],
    stealthIndex: 1,
    explanation:
      "A negation reversed the cabin bag allowance from included to excluded on Economy Lite fares.",
  },
  {
    id: "voltphone-warranty",
    title: "VoltPhone 15 Hardware Warranty",
    category: "Warranty",
    siteLabel: "voltphone.fictional/warranty",
    originalClauses: [
      "Rated 4.7/5 from 2,104 verified buyers.",
      "VoltPhone shall repair or replace manufacturing defects at no cost for 24 months.",
      "Battery capacity checks are available at any authorized service desk.",
      "Proof of purchase is required when submitting a mail-in repair request.",
    ],
    updatedClauses: [
      "Rated 4.7/5 from 2,189 verified buyers.",
      "VoltPhone may repair manufacturing defects at its discretion for 12 months.",
      "Battery capacity checks are available at any authorized service desk.",
      "Proof of purchase is required when submitting a mail-in repair request.",
    ],
    stealthIndex: 1,
    explanation:
      "Obligation weakened from 'shall repair or replace' to 'may repair at its discretion', and warranty length was cut in half (24 -> 12 months).",
  },
  {
    id: "orbithr-offer",
    title: "OrbitLabs Backend Engineer Role",
    category: "Job Listing",
    siteLabel: "orbitlabs.fictional/careers/be",
    originalClauses: [
      "Posted 3 days ago · 64 applicants so far.",
      "Location: Remote-first across India with optional quarterly team offsites.",
      "Compensation band: ₹28L – ₹36L base plus annual performance bonus.",
      "We sponsor work visas for candidates relocating to our Singapore hub.",
    ],
    updatedClauses: [
      "Posted 4 days ago · 91 applicants so far.",
      "Location: Remote-first across India with optional quarterly team offsites.",
      "Compensation band: ₹28L – ₹36L base plus annual performance bonus.",
      "We do not sponsor work visas for candidates relocating to our Singapore hub.",
    ],
    stealthIndex: 3,
    explanation:
      "Visa sponsorship was quietly negated ('sponsor' -> 'do not sponsor'). Applicant count in clause 1 is normal noise.",
  },
  {
    id: "pixelfest-refund",
    title: "PixelFest 2027 Pass Terms",
    category: "Events",
    siteLabel: "pixelfest.fictional/tickets",
    originalClauses: [
      "Only 14 early-bird passes left at this tier!",
      "All workshops include lunch, Wi-Fi access, and recorded talk replays.",
      "Ticket holders can transfer or refund passes until 15 March 2027.",
      "Doors open at 08:30 local time; bring a government photo ID.",
    ],
    updatedClauses: [
      "Only 9 early-bird passes left at this tier!",
      "All workshops include lunch, Wi-Fi access, and recorded talk replays.",
      "Ticket holders cannot refund passes after 1 February 2027; transfers incur a $25 fee.",
      "Doors open at 08:30 local time; bring a government photo ID.",
    ],
    stealthIndex: 2,
    explanation:
      "Refund cutoff moved six weeks earlier (15 March -> 1 February) and a new $25 transfer fee appeared.",
  },
  {
    id: "streamwave-privacy",
    title: "StreamWave Privacy Commitments",
    category: "Privacy",
    siteLabel: "streamwave.fictional/privacy",
    originalClauses: [
      "Page refreshed 8 minutes ago.",
      "We store watch history for 90 days to improve episode resume across devices.",
      "We will never sell personal listening profiles or use voice searches for ad targeting.",
      "You can export a copy of your account history from Settings at any time.",
    ],
    updatedClauses: [
      "Page refreshed 1 minute ago.",
      "We store watch history for 90 days to improve episode resume across devices.",
      "We may share personal listening profiles with ad partners unless you opt out.",
      "You can export a copy of your account history from Settings at any time.",
    ],
    stealthIndex: 2,
    explanation:
      "A hard 'will never sell' commitment was replaced with opt-out sharing with ad partners.",
  },
  {
    id: "citygym-pass",
    title: "CityGym Annual Membership",
    category: "Subscription",
    siteLabel: "citygym.fictional/join",
    originalClauses: [
      "4.8 stars · 620 local member reviews.",
      "Includes 24/7 floor access, locker rooms, and two guest passes each month.",
      "Members may pause billing for up to 60 days per year at no charge.",
      "Cancel anytime online with zero cancellation penalty.",
    ],
    updatedClauses: [
      "4.8 stars · 635 local member reviews.",
      "Includes 24/7 floor access, locker rooms, and two guest passes each month.",
      "Members may pause billing for up to 60 days per year at no charge.",
      "Cancel in person at your home club with 30 days written notice and a $49 exit fee.",
    ],
    stealthIndex: 3,
    explanation:
      "Online penalty-free cancellation was replaced by in-person 30-day notice plus a $49 exit fee.",
  },
  {
    id: "freshcart-delivery",
    title: "FreshCart Grocery Pass",
    category: "Shopping",
    siteLabel: "freshcart.fictional/pass",
    originalClauses: [
      "Order within 2 hrs 14 mins for evening slot.",
      "Free delivery applies to all orders over ₹199 with no surge fees.",
      "Fresh produce is replaced automatically if bruised on arrival.",
      "Pass benefits work on both web and mobile checkout.",
    ],
    updatedClauses: [
      "Order within 1 hr 42 mins for evening slot.",
      "Free delivery applies only to orders over ₹599; peak-hour surge fees may apply.",
      "Fresh produce is replaced automatically if bruised on arrival.",
      "Pass benefits work on both web and mobile checkout.",
    ],
    stealthIndex: 1,
    explanation:
      "Minimum basket tripled from ₹199 to ₹599 and peak-hour surge fees were introduced. The delivery countdown in clause 1 is normal noise.",
  },
];

export function getLocalDateKey(now: Date = new Date()): string {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function getDailyPuzzle(dateKey: string): { puzzle: StealthPuzzle; puzzleNumber: number } {
  const epoch = Date.UTC(2026, 0, 1);
  const [y, m, d] = dateKey.split("-").map(Number);
  const target = Date.UTC(y || 2026, (m || 1) - 1, d || 1);
  const dayOffset = Math.max(0, Math.floor((target - epoch) / 86_400_000));
  const index = dayOffset % STEALTH_PUZZLES.length;
  return {
    puzzle: STEALTH_PUZZLES[index],
    puzzleNumber: dayOffset + 1,
  };
}

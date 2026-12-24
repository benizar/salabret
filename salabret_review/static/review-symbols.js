const check = 'm28.5 15.4 3.6 3.7 6.5-7.15';
const question = 'M28.8 12.6c0-2.2 1.7-3.7 4.1-3.7 2.45 0 4.2 1.45 4.2 3.55 0 2.1-1.6 3.05-2.75 3.8-.9.6-1.45 1.1-1.45 2.3m0 3.25h.02';
const glyphs = {
  accepted: check,
  edited: check,
  manual: check,
  removed: 'm29.45 11.6 7.6 7.6m0-7.6-7.6 7.6',
  pending: question,
  doubt: question,
};

const captureFish = `<path class="capture-fish" d="M6.3 9.5 10 11.6c1.6-1.7 3.4-2.7 5.2-2.9l1.9-2 1.2 2.2c2.2.6 3.9 2 4.8 4.1-1.3 2.5-3.9 4.1-6.8 4.1l-1.4 1.6-1.1-1.9c-1.5-.4-2.8-1.2-3.8-2.4l-3.7 2.1.8-3.5Z"/>
  <path class="capture-fish-gill" d="M17 11.2q-1 1.8 0 3.6"/>
  <circle class="capture-fish-eye" cx="19.8" cy="11.9" r=".82"/>`;

export const clusterFishSymbol = `<svg class="map-cluster-fish" viewBox="5.5 5.5 18.5 14" aria-hidden="true">${captureFish}</svg>`;

/** Reuse the same capture symbol on the map and in the review legend. */
export function captureBadge(status, heading = 0) {
  const state = Object.hasOwn(glyphs, status) ? status : 'pending';
  return `<svg class="capture-badge" data-status="${state}" viewBox="0 0 50 36" aria-hidden="true">
    <g class="capture-orientation" transform="rotate(${heading} 19.5 15)">
      <ellipse class="capture-fish-disc" cx="19.5" cy="15" rx="18.3" ry="13.45"/>
      <g transform="translate(.7 -1.6) scale(1.3)">${captureFish}</g>
      <g class="capture-decision" transform="rotate(${-heading} 39.9 25.2)">
        <circle class="capture-status-disc" cx="39.9" cy="25.2" r="9.1"/>
        <path class="capture-status-glyph" d="${glyphs[state]}" transform="translate(6.95 10.2) translate(32.9 15) scale(.93) translate(-32.9 -15)"/>
      </g>
    </g>
  </svg>`;
}

export const seedFeedSymbol = `<svg class="seed-feed" viewBox="0 0 34 34" aria-hidden="true">
  <circle class="seed-feed-disc" cx="17" cy="17" r="14.25"/>
  <g transform="rotate(-26 12.5 10.9)">
    <rect x="7" y="8" width="11" height="5.8" rx="2.9"/>
    <ellipse cx="9.6" cy="10.9" rx="1.25" ry="1.65"/>
  </g>
  <g transform="rotate(24 21.5 15.3)">
    <rect x="16" y="12.4" width="11" height="5.8" rx="2.9"/>
    <ellipse cx="18.6" cy="15.3" rx="1.25" ry="1.65"/>
  </g>
  <g transform="rotate(16 13.5 21.4)">
    <rect x="8.5" y="18.5" width="10" height="5.8" rx="2.9"/>
    <ellipse cx="11.1" cy="21.4" rx="1.25" ry="1.65"/>
  </g>
</svg>`;

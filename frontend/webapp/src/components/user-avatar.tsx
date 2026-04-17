"use client";

import { useState } from "react";

function initials(name: string, email: string) {
  const src = (name || email || "?").trim();
  const parts = src.split(/[\s@._-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return src.slice(0, 2).toUpperCase();
}

type Props = {
  name: string;
  email: string;
  avatarUrl?: string;
  size?: number;
  className?: string;
};

export function UserAvatar({ name, email, avatarUrl, size = 32, className = "" }: Props) {
  const [failed, setFailed] = useState(false);
  const showImage = avatarUrl && !failed;
  const dimStyle = { width: size, height: size };

  if (showImage) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={avatarUrl}
        alt={name || email}
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
        style={dimStyle}
        className={`shrink-0 rounded-full object-cover ${className}`}
      />
    );
  }

  const fontSize = Math.max(10, Math.round(size * 0.36));
  return (
    <div
      style={{ ...dimStyle, fontSize }}
      className={`shrink-0 flex items-center justify-center rounded-full bg-[#818251] font-medium text-white ${className}`}
    >
      {initials(name, email)}
    </div>
  );
}

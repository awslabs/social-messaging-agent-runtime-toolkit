// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

export function StateExpiry({ ttl }: { ttl: number | null }) {
  if (ttl === null) return "Never";

  const date = new Date(ttl * 1000).toLocaleString();
  // The SDK compares TTLs against the current whole Unix second.
  return ttl < Math.floor(Date.now() / 1000) ? <span title={date}>Expired</span> : date;
}

const key = 'detap.recent-projects';

export function readRecentProjects() {
  try {
    const entries = JSON.parse(localStorage.getItem(key) || '[]');
    return entries.filter(entry => typeof entry.id === 'string' && Number.isFinite(entry.openedAt));
  } catch {
    return [];
  }
}

export function recordProjectOpen(id) {
  const older = readRecentProjects().filter(entry => entry.id !== id);
  try {
    localStorage.setItem(key, JSON.stringify([{id, openedAt:Date.now()}, ...older].slice(0,60)));
  } catch {}
}

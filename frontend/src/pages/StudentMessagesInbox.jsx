import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Bell,
  CheckCircle2,
  ExternalLink,
  MessageSquare,
  Search,
  Send,
  Settings,
  XCircle,
} from 'lucide-react';
import { getToken } from '../api/backendClient';
import { cn } from '../lib/utils';

async function msgFetch(path, options = {}) {
  const token = getToken();
  const resp = await fetch(`/api${path}`, {
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data?.detail || `Request failed (${resp.status})`);
  }
  return data;
}

export default function StudentMessagesInbox() {
  const [threads, setThreads] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState(null);
  const [search, setSearch] = useState('');
  const [onlyUnread, setOnlyUnread] = useState(false);
  const [replyText, setReplyText] = useState('');
  const [sending, setSending] = useState(false);
  // Full conversation for the selected thread — /messages/inbox only returns
  // thread summaries, so the right pane must fetch /messages/inbox/{id}.
  const [activeMessages, setActiveMessages] = useState([]);
  const threadSeq = useRef(0);

  // CallMeBot WhatsApp alert settings
  const [showWaConfig, setShowWaConfig] = useState(false);
  const [waPhone, setWaPhone] = useState('');
  const [waApiKey, setWaApiKey] = useState('');
  const [waHasKey, setWaHasKey] = useState(false);
  const [waEnabled, setWaEnabled] = useState(false);
  const [waStatus, setWaStatus] = useState('');
  const [waStatusOk, setWaStatusOk] = useState(true);
  const [waSaving, setWaSaving] = useState(false);

  // Telegram Bot alert settings
  const [showTgConfig, setShowTgConfig] = useState(false);
  const [tgChatId, setTgChatId] = useState('');
  const [tgBotToken, setTgBotToken] = useState('');
  const [tgHasToken, setTgHasToken] = useState(false);
  const [tgEnabled, setTgEnabled] = useState(false);
  const [tgStatus, setTgStatus] = useState('');
  const [tgStatusOk, setTgStatusOk] = useState(true);
  const [tgSaving, setTgSaving] = useState(false);

  const loadInbox = useCallback(async () => {
    try {
      const data = await msgFetch('/messages/inbox');
      const list = data?.threads || [];
      setThreads(list);
      setSelectedId((prev) => {
        if (prev && list.some((t) => t.studentId === prev)) return prev;
        return list[0]?.studentId || null;
      });
    } catch {
      // keep existing threads
    } finally {
      setLoading(false);
    }
  }, []);

  const loadThread = useCallback(async (studentId) => {
    if (!studentId) {
      threadSeq.current += 1;
      setActiveMessages([]);
      return;
    }
    const seq = ++threadSeq.current;
    try {
      const data = await msgFetch(`/messages/inbox/${encodeURIComponent(studentId)}`);
      if (seq !== threadSeq.current) return; // a newer selection superseded this fetch
      setActiveMessages(Array.isArray(data?.messages) ? data.messages : []);
      // Opening a thread marks it read server-side; mirror that in the list badges.
      setThreads((prev) => prev.map((t) => (
        t.studentId === studentId ? { ...t, unreadForMentor: 0, unreadCount: 0 } : t
      )));
    } catch {
      // keep what is on screen; the next poll retries
    }
  }, []);

  const loadWaConfig = useCallback(async () => {
    try {
      const data = await msgFetch('/messages/whatsapp-alert-config');
      setWaPhone(data?.phone || '');
      setWaHasKey(Boolean(data?.hasApiKey));
      setWaEnabled(Boolean(data?.enabled));
    } catch {
      // ignore
    }
  }, []);

  const loadTgConfig = useCallback(async () => {
    try {
      const data = await msgFetch('/messages/telegram-alert-config');
      setTgChatId(data?.chatId || '');
      setTgHasToken(Boolean(data?.hasBotToken));
      setTgEnabled(Boolean(data?.enabled));
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    setActiveMessages([]);
    loadThread(selectedId);
    loadInbox();
    loadWaConfig();
    loadTgConfig();
    const id = setInterval(() => {
      loadInbox();
      loadThread(selectedId);
    }, 20000);
    return () => clearInterval(id);
  }, [loadInbox, loadThread, loadWaConfig, loadTgConfig, selectedId]);

  const filteredThreads = useMemo(() => {
    const q = search.trim().toLowerCase();
    return threads.filter((t) => {
      if (onlyUnread && !(t.unreadCount > 0)) return false;
      if (!q) return true;
      const hay = `${t.studentId} ${t.studentName || ''} ${t.batch || ''} ${t.lastMessage?.text || ''}`.toLowerCase();
      return hay.includes(q);
    });
  }, [threads, search, onlyUnread]);

  const activeThread = useMemo(
    () => threads.find((t) => t.studentId === selectedId) || null,
    [threads, selectedId],
  );

  const totalUnread = useMemo(
    () => threads.reduce((acc, t) => acc + (Number(t.unreadCount) || 0), 0),
    [threads],
  );

  const handleSendReply = async (e) => {
    e.preventDefault();
    if (!activeThread || !replyText.trim() || sending) return;
    setSending(true);
    try {
      await msgFetch('/messages/reply', {
        method: 'POST',
        body: JSON.stringify({
          studentId: activeThread.studentId,
          text: replyText.trim(),
        }),
      });
      setReplyText('');
      await loadInbox();
      await loadThread(activeThread.studentId);
    } finally {
      setSending(false);
    }
  };

  const handleSaveWaConfig = async (e) => {
    e.preventDefault();
    setWaSaving(true);
    setWaStatus('');
    try {
      const data = await msgFetch('/messages/whatsapp-alert-config', {
        method: 'POST',
        body: JSON.stringify({
          phone: waPhone,
          apiKey: waApiKey,
          enabled: waEnabled,
        }),
      });
      setWaHasKey(Boolean(data?.hasApiKey));
      setWaApiKey('');
      setWaStatusOk(true);
      setWaStatus('Saved! WhatsApp alerts updated.');
    } catch (err) {
      setWaStatusOk(false);
      setWaStatus(err?.message || 'Failed to save.');
    } finally {
      setWaSaving(false);
    }
  };

  const handleTestWa = async () => {
    setWaStatusOk(true);
    setWaStatus('Sending test WhatsApp alert...');
    try {
      const data = await msgFetch('/messages/whatsapp-alert-test', { method: 'POST' });
      setWaStatus(data?.detail || 'Test WhatsApp alert sent!');
    } catch (err) {
      setWaStatusOk(false);
      setWaStatus(err?.message || 'Test failed.');
    }
  };

  const handleSaveTgConfig = async (e) => {
    e.preventDefault();
    setTgSaving(true);
    setTgStatus('');
    try {
      const data = await msgFetch('/messages/telegram-alert-config', {
        method: 'POST',
        body: JSON.stringify({
          chatId: tgChatId,
          botToken: tgBotToken,
          enabled: tgEnabled,
        }),
      });
      setTgHasToken(Boolean(data?.hasBotToken));
      setTgBotToken('');
      setTgStatusOk(true);
      setTgStatus('Saved! Telegram alerts updated.');
    } catch (err) {
      setTgStatusOk(false);
      setTgStatus(err?.message || 'Failed to save.');
    } finally {
      setTgSaving(false);
    }
  };

  const handleTestTg = async () => {
    setTgStatusOk(true);
    setTgStatus('Sending test Telegram alert...');
    try {
      const data = await msgFetch('/messages/telegram-alert-test', { method: 'POST' });
      setTgStatus(data?.detail || 'Test Telegram alert sent!');
    } catch (err) {
      setTgStatusOk(false);
      setTgStatus(err?.message || 'Test failed.');
    }
  };

  return (
    <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <MessageSquare className="w-5 h-5 text-[#2563EB]" />
            Student Messages Inbox
            {totalUnread > 0 && (
              <span className="px-2 py-0.5 text-xs font-bold rounded-full bg-rose-600 text-white">
                {totalUnread} unread
              </span>
            )}
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
            Reply to students instantly — live Telegram & WhatsApp alerts on every new student message.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowTgConfig((v) => !v)}
            className={cn(
              'inline-flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-semibold border transition-colors',
              tgEnabled
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800 dark:bg-emerald-950/40 dark:border-emerald-800 dark:text-emerald-300'
                : 'bg-white border-slate-200 text-slate-700 dark:bg-slate-900 dark:border-slate-700 dark:text-slate-200',
            )}
          >
            <Bell className="w-3.5 h-3.5" />
            Telegram Alerts: {tgEnabled ? 'ON' : 'OFF'}
            <Settings className="w-3.5 h-3.5 opacity-70" />
          </button>

          <button
            type="button"
            onClick={() => setShowWaConfig((v) => !v)}
            className={cn(
              'inline-flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-semibold border transition-colors',
              waEnabled
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800 dark:bg-emerald-950/40 dark:border-emerald-800 dark:text-emerald-300'
                : 'bg-white border-slate-200 text-slate-700 dark:bg-slate-900 dark:border-slate-700 dark:text-slate-200',
            )}
          >
            <Bell className="w-3.5 h-3.5" />
            WhatsApp Alerts: {waEnabled ? 'ON' : 'OFF'}
            <Settings className="w-3.5 h-3.5 opacity-70" />
          </button>
        </div>
      </div>

      {showTgConfig && (
        <form
          onSubmit={handleSaveTgConfig}
          className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 space-y-3"
        >
          <div className="flex items-center justify-between">
            <div className="text-sm font-semibold text-slate-900 dark:text-white">
              Telegram Bot Alert Setup (100% Free &amp; Instant)
            </div>
            <label className="inline-flex items-center gap-2 text-xs font-medium cursor-pointer">
              <input
                type="checkbox"
                checked={tgEnabled}
                onChange={(e) => setTgEnabled(e.target.checked)}
                className="rounded border-slate-300"
              />
              Enable Telegram Alerts
            </label>
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            1. Open <b>@BotFather</b> on Telegram → send <code className="px-1 py-0.5 bg-slate-100 dark:bg-slate-800 rounded">/newbot</code> → copy your <b>Bot Token</b> (and send <b>/start</b> to your new bot). 2. Open <b>@userinfobot</b> on Telegram → copy your numeric <b>Id</b> (Chat ID).
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <input
              type="text"
              value={tgChatId}
              onChange={(e) => setTgChatId(e.target.value)}
              placeholder="Telegram Chat ID (e.g. 123456789)"
              className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
            />
            <input
              type="password"
              value={tgBotToken}
              onChange={(e) => setTgBotToken(e.target.value)}
              placeholder={tgHasToken ? 'Bot Token saved (leave blank to keep)' : 'Telegram Bot Token'}
              className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
            />
            <div className="flex items-center gap-2">
              <button
                type="submit"
                disabled={tgSaving}
                className="h-9 px-4 rounded-lg bg-[#2563EB] text-white text-xs font-semibold hover:bg-blue-700 disabled:opacity-50"
              >
                {tgSaving ? 'Saving...' : 'Save'}
              </button>
              <button
                type="button"
                onClick={handleTestTg}
                className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 text-xs font-semibold hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                Send Test
              </button>
            </div>
          </div>
          {tgStatus && (
            <div className={cn('text-xs font-medium flex items-center gap-1.5', tgStatusOk ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400')}>
              {tgStatusOk ? <CheckCircle2 className="w-3.5 h-3.5" /> : <XCircle className="w-3.5 h-3.5" />}
              {tgStatus}
            </div>
          )}
        </form>
      )}

      {showWaConfig && (
        <form
          onSubmit={handleSaveWaConfig}
          className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 space-y-3"
        >
          <div className="flex items-center justify-between">
            <div className="text-sm font-semibold text-slate-900 dark:text-white">
              CallMeBot Free WhatsApp Alert Setup
            </div>
            <label className="inline-flex items-center gap-2 text-xs font-medium cursor-pointer">
              <input
                type="checkbox"
                checked={waEnabled}
                onChange={(e) => setWaEnabled(e.target.checked)}
                className="rounded border-slate-300"
              />
              Enable WhatsApp Alerts
            </label>
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            1. Add <b>+34 644 71 98 38</b> to your contacts and send{' '}
            <code className="px-1 py-0.5 bg-slate-100 dark:bg-slate-800 rounded">
              I allow callmebot to send me messages
            </code>{' '}
            on WhatsApp. 2. Paste your phone (with country code, e.g. 9198...) and API key below.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <input
              type="text"
              value={waPhone}
              onChange={(e) => setWaPhone(e.target.value)}
              placeholder="WhatsApp Phone (e.g. 919876543210)"
              className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
            />
            <input
              type="password"
              value={waApiKey}
              onChange={(e) => setWaApiKey(e.target.value)}
              placeholder={waHasKey ? 'API Key saved (leave blank to keep)' : 'CallMeBot API Key'}
              className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
            />
            <div className="flex items-center gap-2">
              <button
                type="submit"
                disabled={waSaving}
                className="h-9 px-4 rounded-lg bg-[#2563EB] text-white text-xs font-semibold hover:bg-blue-700 disabled:opacity-50"
              >
                {waSaving ? 'Saving...' : 'Save'}
              </button>
              <button
                type="button"
                onClick={handleTestWa}
                className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 text-xs font-semibold hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                Send Test
              </button>
            </div>
          </div>
          {waStatus && (
            <div className={cn('text-xs font-medium flex items-center gap-1.5', waStatusOk ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400')}>
              {waStatusOk ? <CheckCircle2 className="w-3.5 h-3.5" /> : <XCircle className="w-3.5 h-3.5" />}
              {waStatus}
            </div>
          )}
        </form>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden min-h-[540px]">
        {/* Left Thread List */}
        <div className="lg:col-span-4 border-b lg:border-b-0 lg:border-r border-slate-200 dark:border-slate-800 flex flex-col">
          <div className="p-3 border-b border-slate-200 dark:border-slate-800 space-y-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search student or message..."
                className="w-full h-8 pl-8 pr-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-xs"
              />
            </div>
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-400 cursor-pointer">
              <input
                type="checkbox"
                checked={onlyUnread}
                onChange={(e) => setOnlyUnread(e.target.checked)}
                className="rounded border-slate-300"
              />
              Unread only
            </label>
          </div>

          <div className="flex-1 overflow-y-auto max-h-[520px] divide-y divide-slate-100 dark:divide-slate-800">
            {loading ? (
              <div className="p-6 text-center text-xs text-slate-400">Loading messages...</div>
            ) : filteredThreads.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-400">No messages found.</div>
            ) : (
              filteredThreads.map((t) => {
                const isActive = t.studentId === selectedId;
                return (
                  <button
                    key={t.studentId}
                    type="button"
                    onClick={() => setSelectedId(t.studentId)}
                    className={cn(
                      'w-full text-left p-3 transition-colors hover:bg-slate-50 dark:hover:bg-slate-800/50',
                      isActive && 'bg-blue-50/70 dark:bg-blue-950/30',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-900 dark:text-white truncate">
                        {t.studentName || t.studentId}
                      </span>
                      {t.unreadCount > 0 && (
                        <span className="px-1.5 py-0.5 text-[10px] font-bold rounded-full bg-rose-600 text-white">
                          {t.unreadCount}
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400">
                      {t.studentId} {t.batch ? `· ${t.batch}` : ''}
                    </div>
                    {t.lastMessage?.text && (
                      <div className="text-xs text-slate-600 dark:text-slate-300 truncate mt-1">
                        {t.lastMessage.from === 'mentor' ? 'You: ' : ''}
                        {t.lastMessage.text}
                      </div>
                    )}
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* Right Chat Pane */}
        <div className="lg:col-span-8 flex flex-col">
          {!activeThread ? (
            <div className="flex-1 flex items-center justify-center text-xs text-slate-400 p-8">
              Select a student conversation to view and reply.
            </div>
          ) : (
            <>
              <div className="p-3.5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2">
                <div>
                  <Link
                    to={`/students/${activeThread.studentId}`}
                    className="text-sm font-bold text-slate-900 dark:text-white hover:text-[#2563EB]"
                  >
                    {activeThread.studentName || activeThread.studentId}
                  </Link>
                  <div className="text-xs text-slate-500 dark:text-slate-400">
                    {activeThread.studentId} {activeThread.batch ? `· ${activeThread.batch}` : ''}
                  </div>
                </div>
                {activeThread.phone && (
                  <a
                    href={`https://wa.me/${String(activeThread.phone).replace(/\D/g, '')}`}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300 text-xs font-semibold hover:bg-emerald-100"
                  >
                    Open in WhatsApp
                    <ExternalLink className="w-3 h-3" />
                  </a>
                )}
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-2.5 max-h-[420px] bg-slate-50/50 dark:bg-slate-950/40">
                {activeMessages.length === 0 && (
                  <div className="text-xs text-slate-400 text-center py-6">
                    No messages in this conversation yet.
                  </div>
                )}
                {activeMessages.map((m) => {
                  const isMentor = m.from === 'mentor';
                  return (
                    <div
                      key={m.id || `${m.at}-${m.text}`}
                      className={cn('flex', isMentor ? 'justify-end' : 'justify-start')}
                    >
                      <div
                        className={cn(
                          'max-w-[78%] rounded-xl px-3.5 py-2 text-xs shadow-sm',
                          isMentor
                            ? 'bg-[#2563EB] text-white'
                            : 'bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-100 border border-slate-200 dark:border-slate-700',
                        )}
                      >
                        <div className="whitespace-pre-wrap">{m.text}</div>
                        {m.at && (
                          <div
                            className={cn(
                              'text-[10px] mt-1',
                              isMentor ? 'text-blue-100' : 'text-slate-400',
                            )}
                          >
                            {new Date(m.at).toLocaleString()}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>

              <form
                onSubmit={handleSendReply}
                className="p-3 border-t border-slate-200 dark:border-slate-800 flex items-center gap-2"
              >
                <input
                  type="text"
                  value={replyText}
                  onChange={(e) => setReplyText(e.target.value)}
                  placeholder="Type your reply..."
                  className="flex-1 h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
                />
                <button
                  type="submit"
                  disabled={sending || !replyText.trim()}
                  className="h-9 px-4 rounded-lg bg-[#2563EB] text-white text-xs font-semibold inline-flex items-center gap-1.5 hover:bg-blue-700 disabled:opacity-50"
                >
                  <Send className="w-3.5 h-3.5" />
                  {sending ? 'Sending...' : 'Reply'}
                </button>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

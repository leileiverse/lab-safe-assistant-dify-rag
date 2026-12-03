import { useEffect, useRef, useState } from 'react';
import { useChat, useFeedback, useMetaAndHealth, useSearch, useStats } from '../hooks/useApi';
import type { ChatResponse, Citation } from '../types/api';
import ChatMessage, { type Msg } from '../components/ChatMessage';
import Sidebar from '../components/Sidebar';
import MetaPanel from '../components/MetaPanel';
import { Topbar, Footbar } from '../components/StatusBar';
import ChatInput from '../components/ChatInput';
import Thinking from '../components/Thinking';
import EmptyHero from '../components/EmptyHero';
import ChatHeader from '../components/ChatHeader';
import Icon from '../components/Icon';
import MobileNavigation from '../components/MobileNavigation';
import { useAuth } from '../contexts/AuthContext';

function nowHHMM(): string {
  const d = new Date();
  return (
    d.getHours().toString().padStart(2, '0') +
    ':' +
    d.getMinutes().toString().padStart(2, '0')
  );
}

interface AppError {
  kind: 'backend' | 'network' | 'http';
  msg: string;
  lastQ?: string;
}

const STORAGE_KEY = 'labsafe_chat_session';

function loadSession(): { messages: Msg[]; sessionId: string } {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed.messages)) {
        return { messages: parsed.messages, sessionId: parsed.sessionId || '' };
      }
    }
  } catch {
    // ignore parse errors
  }
  return { messages: [], sessionId: '' };
}

function saveSession(messages: Msg[], sessionId: string) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ messages, sessionId }));
  } catch {
    // ignore storage errors (e.g. quota exceeded)
  }
}

export default function ChatPage() {
  const { logout } = useAuth();
  const { loading, error: metaError, meta, health, healthChecked } = useMetaAndHealth();
  const { send, busy } = useChat();
  const { search, busy: searchBusy } = useSearch();
  const { stats, loading: statsLoading } = useStats();
  const { submitFeedback } = useFeedback();

  const saved = loadSession();
  const [messages, setMessages] = useState<Msg[]>(saved.messages);
  const [input, setInput] = useState('');
  const [sessionId, setSessionId] = useState(saved.sessionId);
  const [flashIdx, setFlashIdx] = useState(-1);
  const [error, setError] = useState<AppError | null>(null);
  const [lastSearchCitations, setLastSearchCitations] = useState<Citation[]>([]);
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);
  const [llmOn, setLlmOn] = useState<boolean>(() => {
    try {
      return localStorage.getItem('labsafe_llm_enhance') === '1';
    } catch {
      return false;
    }
  });

  const toggleLlm = () => {
    setLlmOn((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('labsafe_llm_enhance', next ? '1' : '0');
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

  // Persist session to localStorage whenever messages change.
  useEffect(() => {
    saveSession(messages, sessionId);
  }, [messages, sessionId]);

  // Lift backend connectivity failures into the inline alert.
  useEffect(() => {
    if (metaError) {
      setError({ kind: 'backend', msg: '后端服务未启动，请检查服务状态。' });
    }
  }, [metaError]);

  // Auto-scroll when messages or busy state changes.
  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' });
    }
  }, [messages.length, busy]);

  const focusComposer = () => {
    if (composerRef.current) {
      composerRef.current.focus();
      const v = composerRef.current.value;
      composerRef.current.setSelectionRange(v.length, v.length);
    }
  };

  const onPickQuick = (q: string, i: number) => {
    setInput(q);
    setFlashIdx(i);
    window.setTimeout(() => setFlashIdx(-1), 200);
    window.setTimeout(focusComposer, 0);
  };

  const submit = async () => {
    const q = input.trim();
    if (!q || busy || searchBusy) return;
    setError(null);
    setLastSearchCitations([]);
    const userMsg: Msg = { role: 'user', text: q, time: nowHHMM() };
    setMessages((m) => [...m, userMsg]);
    setInput('');
    try {
      const resp: ChatResponse = await send({ question: q, mode: 'lab', session_id: sessionId, llm: llmOn });
      if (resp.session_id) {
        setSessionId(resp.session_id);
      }
      setMessages((m) => [...m, { role: 'ai', time: nowHHMM(), resp, userQuestion: q }]);
    } catch (e) {
      const msg = e instanceof Error ? e.message : '网络请求失败';
      setError({ kind: 'network', msg: `请求失败：${msg}`, lastQ: q });
      setInput(q);
    }
  };

  const submitSearch = async () => {
    const q = input.trim();
    if (!q || busy || searchBusy) return;
    setError(null);
    const userMsg: Msg = { role: 'user', text: `【知识库检索】${q}`, time: nowHHMM() };
    setMessages((m) => [...m, userMsg]);
    setInput('');
    try {
      const data = await search(q, 5);
      setLastSearchCitations(data.citations);
      // 构造一个伪 ChatResponse 用于显示检索结果
      const pseudoResp: ChatResponse = {
        answer: `本地知识库命中 **${data.count}** 条相关记录。`,
        mode: 'lab',
        model: 'kb-search',
        decision: 'dify_answer',
        risk_level: '',
        matched_rule_id: '',
        matched_rule_action: '',
        low_confidence: false,
        low_confidence_reason: '',
        followup_logged: false,
        elapsed_ms: 0,
        session_id: sessionId,
        citations: data.citations,
        timings: {
          total_ms: 0,
          retrieve_ms: 0,
          rule_ms: 0,
          cache_lookup_ms: 0,
          upstream_ms: 0,
          cache_hit: false,
        },
      };
      setMessages((m) => [...m, { role: 'ai', time: nowHHMM(), resp: pseudoResp, userQuestion: q }]);
    } catch (e) {
      const msg = e instanceof Error ? e.message : '检索失败';
      setError({ kind: 'network', msg: `检索失败：${msg}`, lastQ: q });
      setInput(q);
    }
  };

  const newChat = () => {
    setMessages([]);
    setInput('');
    setSessionId('');
    setError(null);
    setLastSearchCitations([]);
    try { localStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
  };

  const submitMessageFeedback = async (
    resp: ChatResponse,
    rating: 'useful' | 'not_useful',
    userQuestion?: string,
  ) => {
    const comment =
      rating === 'not_useful'
        ? (window.prompt('可以补充一下哪里不满意吗？（可留空）') || '').trim()
        : '';
    await submitFeedback({
      session_id: resp.session_id || sessionId,
      question: userQuestion || '',
      answer: resp.answer,
      rating,
      comment,
    });
  };

  const history = messages
    .filter((m): m is Extract<Msg, { role: 'user' }> => m.role === 'user')
    .slice(-5)
    .reverse()
    .map((m) => m.text);

  const userTurns = messages.filter((m) => m.role === 'user').length;

  return (
    <div className={`app ${loading ? 'loading-fade' : 'loaded'}`}>
      <Topbar
        health={health}
        healthChecked={healthChecked}
        onOpenNavigation={() => setMobileNavigationOpen(true)}
      />
      <Sidebar
        onPick={onPickQuick}
        onNew={newChat}
        history={history}
        flashIdx={flashIdx}
        onHistoryClick={(q) => { setInput(q); focusComposer(); }}
      />

      <main className="main">
        <ChatHeader count={userTurns} llmOn={llmOn} onToggleLlm={toggleLlm} />

        <div className="chat-scroll" ref={scrollRef}>
          <div className="chat-stream">
            {error && (
              <div className={`alert ${error.kind === 'backend' ? 'err' : 'warn'}`}>
                <span className="a-icon"><Icon name="alert" size={16} /></span>
                <div>
                  <div className="a-title">
                    {error.kind === 'backend' ? '服务连接失败' : '网络请求异常'}
                  </div>
                  <div className="a-body">{error.msg}</div>
                </div>
                {error.kind !== 'backend' && (
                  <button
                    className="retry"
                    onClick={() => {
                      setError(null);
                      if (error.lastQ) setInput(error.lastQ);
                    }}
                  >
                    重试
                  </button>
                )}
              </div>
            )}

            {messages.length === 0 && !error && <EmptyHero onPick={onPickQuick} />}

            {messages.map((m, i) => (
              <ChatMessage key={i} msg={m} onFeedback={submitMessageFeedback} />
            ))}

            {busy && <Thinking />}
          </div>
        </div>

        <ChatInput
          ref={composerRef}
          value={input}
          onChange={setInput}
          onSubmit={submit}
          onSearch={submitSearch}
          busy={busy}
          searchBusy={searchBusy}
        />
      </main>

      <MetaPanel
        meta={meta}
        health={health}
        loading={loading || statsLoading}
        stats={stats}
        lastSearchCitations={lastSearchCitations}
      />
      <MobileNavigation
        open={mobileNavigationOpen}
        onClose={() => setMobileNavigationOpen(false)}
        onNew={newChat}
        history={history}
        onHistoryClick={(q) => {
          setInput(q);
          window.setTimeout(focusComposer, 0);
        }}
        onLogout={logout}
      />
      <Footbar meta={meta} />
    </div>
  );
}

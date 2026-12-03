interface Props {
  count: number;
  llmOn: boolean;
  onToggleLlm: () => void;
}

export default function ChatHeader({ count, llmOn, onToggleLlm }: Props) {
  return (
    <div className="chat-header">
      <div className="chat-title">
        <h2>
          实验室安全问答
          {count > 0 && (
            <span style={{ fontSize: 12, color: 'var(--text-3)', fontWeight: 400 }}>
              {' '}· 已进行 {count} 轮对话
            </span>
          )}
        </h2>
        <span className="lane">本地知识库 + 规则引擎（Dify 已停用）</span>
      </div>
      <div className="mode-switch" role="group" aria-label="AI 增强开关">
        <button
          type="button"
          className={llmOn ? 'on' : ''}
          aria-pressed={llmOn}
          onClick={onToggleLlm}
          title="开启后：检索到的知识库条目交给大模型改写成更贴题的回答；应急类问题仍由规则引擎直接回答，不经过模型"
        >
          AI 增强 {llmOn ? '开' : '关'}
        </button>
      </div>
    </div>
  );
}

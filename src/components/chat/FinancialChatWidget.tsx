import { useEffect, useRef, useState, type FormEvent } from "react";
import { Bot, MessageCircle, Send, Sparkles, X, Loader2 } from "lucide-react";
import ReactMarkdown from "react-markdown";
import { apiClient } from "@/services/apiClient";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Period = "this_month" | "last_month" | "3m" | "6m" | "12m" | "all";
type Message = { role: "user" | "assistant"; content: string };

const suggestions = [
  "Where is most of my money going?",
  "How much did I save this month?",
  "What are my biggest expenses?",
  "Am I close to any budget limits?",
];

export function FinancialChatWidget() {
  const [open, setOpen] = useState(false);
  const [period, setPeriod] = useState<Period>("this_month");
  const [messages, setMessages] = useState<Message[]>([
    {
      role: "assistant",
      content: "Hi! I'm MoneyMind. Ask me about your spending, income, savings, or budgets.",
    },
  ]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading, open]);

  async function sendMessage(raw: string) {
    const message = raw.trim();
    if (!message || loading) return;
    setMessages((current) => [...current, { role: "user", content: message }]);
    setInput("");
    setLoading(true);
    try {
      const result = await apiClient.post<{ reply: string; period: string; has_data: boolean }>(
        "/api/chat",
        { message, period },
      );
      setMessages((current) => [...current, { role: "assistant", content: result.reply }]);
    } catch (error) {
      const text =
        error instanceof Error ? error.message : "Something went wrong. Please try again.";
      setMessages((current) => [...current, { role: "assistant", content: text }]);
    } finally {
      setLoading(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void sendMessage(input);
  }

  return (
    <div className="fixed bottom-5 right-5 z-[60]">
      {open ? (
        <section className="flex h-[min(680px,calc(100dvh-2.5rem))] w-[min(390px,calc(100vw-2rem))] flex-col overflow-hidden rounded-2xl border bg-background shadow-2xl">
          <header className="flex items-center justify-between bg-primary px-4 py-3 text-primary-foreground">
            <div className="flex items-center gap-2">
              <span className="grid size-9 place-items-center rounded-xl bg-primary-foreground/15">
                <Sparkles className="size-5" />
              </span>
              <div>
                <p className="text-sm font-semibold">MoneyMind Assistant</p>
                <p className="text-xs opacity-80">Your personal financial insights</p>
              </div>
            </div>
            <Button
              variant="ghost"
              size="icon"
              className="text-primary-foreground hover:bg-primary-foreground/15 hover:text-primary-foreground"
              onClick={() => setOpen(false)}
              aria-label="Close chat"
            >
              <X className="size-5" />
            </Button>
          </header>

          <div className="border-b px-3 py-2">
            <label
              className="mb-1 block text-[11px] font-medium text-muted-foreground"
              htmlFor="chat-period"
            >
              Analyse period
            </label>
            <select
              id="chat-period"
              value={period}
              onChange={(event) => setPeriod(event.target.value as Period)}
              className="h-9 w-full rounded-md border bg-background px-2 text-sm"
            >
              <option value="this_month">This month</option>
              <option value="last_month">Last month</option>
              <option value="3m">Last 3 months</option>
              <option value="6m">Last 6 months</option>
              <option value="12m">Last 12 months</option>
              <option value="all">All recorded time</option>
            </select>
          </div>

          <div className="flex-1 space-y-3 overflow-y-auto px-3 py-4">
            {messages.map((message, index) => (
              <div
                key={`${index}-${message.role}`}
                className={`flex ${message.role === "user" ? "justify-end" : "justify-start"}`}
              >
                <div
                  className={`max-w-[88%] rounded-2xl px-3 py-2.5 text-sm leading-relaxed ${message.role === "user" ? "whitespace-pre-wrap rounded-br-md bg-primary text-primary-foreground" : "rounded-bl-md bg-muted text-foreground"}`}
                >
                  {message.role === "assistant" && <Bot className="mb-1 inline size-3.5" />}
                  {message.role === "assistant" ? (
                    <ReactMarkdown
                      components={{
                        p: ({ node: _node, ...props }) => (
                          <p className="mb-2 last:mb-0" {...props} />
                        ),
                        strong: ({ node: _node, ...props }) => (
                          <strong className="font-semibold" {...props} />
                        ),
                        ul: ({ node: _node, ...props }) => (
                          <ul className="mb-2 list-disc space-y-1 pl-5 last:mb-0" {...props} />
                        ),
                        ol: ({ node: _node, ...props }) => (
                          <ol className="mb-2 list-decimal space-y-1 pl-5 last:mb-0" {...props} />
                        ),
                        li: ({ node: _node, ...props }) => <li className="pl-0.5" {...props} />,
                        h1: ({ node: _node, ...props }) => (
                          <h1 className="mb-2 text-base font-semibold" {...props} />
                        ),
                        h2: ({ node: _node, ...props }) => (
                          <h2 className="mb-2 text-sm font-semibold" {...props} />
                        ),
                        h3: ({ node: _node, ...props }) => (
                          <h3 className="mb-2 text-sm font-semibold" {...props} />
                        ),
                      }}
                    >
                      {message.content}
                    </ReactMarkdown>
                  ) : (
                    message.content
                  )}
                </div>
              </div>
            ))}
            {loading && (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-4 animate-spin" /> Reviewing your financial summary…
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {messages.length <= 1 && (
            <div className="flex flex-wrap gap-2 border-t px-3 py-3">
              {suggestions.map((suggestion) => (
                <button
                  key={suggestion}
                  onClick={() => void sendMessage(suggestion)}
                  className="rounded-full border px-3 py-1.5 text-left text-xs text-muted-foreground transition-colors hover:border-primary hover:text-foreground"
                >
                  {suggestion}
                </button>
              ))}
            </div>
          )}

          <form onSubmit={onSubmit} className="flex items-center gap-2 border-t p-3">
            <Input
              value={input}
              onChange={(event) => setInput(event.target.value)}
              placeholder="Ask about your money…"
              maxLength={1200}
              disabled={loading}
              aria-label="Message MoneyMind"
            />
            <Button
              type="submit"
              size="icon"
              disabled={loading || !input.trim()}
              aria-label="Send message"
            >
              <Send className="size-4" />
            </Button>
          </form>
        </section>
      ) : (
        <Button
          onClick={() => setOpen(true)}
          className="size-14 rounded-full shadow-lg"
          aria-label="Open financial assistant"
        >
          <MessageCircle className="size-6" />
        </Button>
      )}
    </div>
  );
}

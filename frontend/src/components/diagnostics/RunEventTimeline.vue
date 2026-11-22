<script setup lang="ts">
// 事件时间线：只渲染序号/类型/角色/工具名/计数/安全布尔/可确认时间等白名单字段
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import UiTag from '../ui/UiTag.vue';
import type { RunDiagnosticEvent } from '../../realtime/runEventCursor';

const props = defineProps<{
  events: RunDiagnosticEvent[];
  // 时间线是否因缺口暂停收帧（用于顶部状态提示，而非阻断渲染）
  feedStatus: 'connecting' | 'live' | 'gap' | 'paused';
  gapFromSeq: number | null;
  bufferedCount: number;
}>();

const emit = defineEmits<{
  manualRetry: [];
}>();

const { t } = useI18n();

// 事件类型显示名：未知类型统一显示 run.unknown，不猜测语义
function eventTypeLabel(eventType: string): string {
  const knownPrefixes = ['run.', 'agent.', 'tool.', 'room.', 'job.'];
  if (knownPrefixes.some((prefix) => eventType.startsWith(prefix))) {
    return eventType;
  }
  return t('diagnostics.unknownEventType');
}

// payload 摘要已在游标层收敛为白名单字段，这里只负责排版，不再读原始 payload
const eventSummaries = computed(() => props.events.map((event) => ({
  event,
  role: event.payload.role,
  toolName: event.payload.tool_name,
  count: event.payload.count,
  safeBooleans: Object.entries(event.payload.flags).map(([key, value]) => ({ key, value })),
})));

// 顶部状态条文案
const feedStatusLabel = computed(() => t(`diagnostics.feedStatus.${props.feedStatus}`));
const feedStatusTone = computed<'success' | 'danger' | 'info' | 'muted'>(() => {
  switch (props.feedStatus) {
    case 'live':
      return 'success';
    case 'gap':
      return 'info';
    case 'paused':
      return 'danger';
    default:
      return 'muted';
  }
});

// 事件时间展示：可确认时间或「未知时间」，不编造
function timeLabel(occurredAt: string | null): string {
  if (occurredAt === null) {
    return t('diagnostics.unknownTime');
  }
  const parsed = new Date(occurredAt);
  if (Number.isNaN(parsed.getTime())) {
    return t('diagnostics.unknownTime');
  }
  return parsed.toLocaleString();
}
</script>

<template>
  <section class="event-timeline">
    <header class="event-timeline__header">
      <UiTag :tone="feedStatusTone" size="sm" shape="pill">{{ feedStatusLabel }}</UiTag>
      <span v-if="bufferedCount > 0" class="event-timeline__buffer-hint">
        {{ t('diagnostics.bufferedCount', { count: bufferedCount }) }}
      </span>
      <button
        v-if="feedStatus === 'gap' || feedStatus === 'paused'"
        type="button"
        class="ghost-button event-timeline__retry"
        @click="emit('manualRetry')"
      >
        {{ t('diagnostics.manualRetry') }}
      </button>
    </header>

    <p
      v-if="feedStatus === 'gap' || feedStatus === 'paused'"
      class="event-timeline__gap-warning"
      role="alert"
    >
      {{ t('diagnostics.gapWarning', { seq: gapFromSeq ?? '-' }) }}
    </p>

    <ol v-if="eventSummaries.length > 0" class="event-timeline__list">
      <li
        v-for="summary in eventSummaries"
        :key="summary.event.seq"
        class="event-timeline__item"
      >
        <div class="event-timeline__meta">
          <span class="event-timeline__seq">#{{ summary.event.seq }}</span>
          <UiTag tone="muted" size="xs" shape="rounded">{{ eventTypeLabel(summary.event.event_type) }}</UiTag>
          <span v-if="summary.role" class="event-timeline__field">
            {{ t('diagnostics.eventRole') }}: {{ summary.role }}
          </span>
          <span v-if="summary.toolName" class="event-timeline__field">
            {{ t('diagnostics.eventTool') }}: {{ summary.toolName }}
          </span>
          <span v-if="summary.count !== null" class="event-timeline__field">
            {{ t('diagnostics.eventCount') }}: {{ summary.count }}
          </span>
          <span
            v-for="flag in summary.safeBooleans"
            :key="flag.key"
            class="event-timeline__field"
          >
            {{ flag.key }}: {{ flag.value ? t('diagnostics.booleanTrue') : t('diagnostics.booleanFalse') }}
          </span>
          <span class="event-timeline__time">{{ timeLabel(summary.event.occurred_at) }}</span>
        </div>
      </li>
    </ol>
    <p v-else class="event-timeline__empty">{{ t('diagnostics.noEvents') }}</p>
  </section>
</template>

<style scoped>
.event-timeline {
  display: grid;
  gap: 12px;
}

.event-timeline__header {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.event-timeline__buffer-hint {
  color: var(--muted);
  font-size: 0.76rem;
}

.event-timeline__retry {
  margin-left: auto;
}

.event-timeline__gap-warning {
  padding: 10px 12px;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
  background: rgba(255, 170, 0, 0.08);
  font-size: 0.8rem;
}

.event-timeline__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.event-timeline__item {
  padding: 10px 12px;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
}

.event-timeline__meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 0.78rem;
}

.event-timeline__seq {
  font-family: monospace;
  color: var(--text-strong);
}

.event-timeline__field {
  color: var(--muted);
}

.event-timeline__time {
  margin-left: auto;
  color: var(--muted);
  font-size: 0.74rem;
}

.event-timeline__empty {
  color: var(--muted);
  font-size: 0.8rem;
}
</style>

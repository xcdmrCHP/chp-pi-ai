<script setup lang="ts">
// 运行状态徽章：按状态映射色调与文案，未知状态按 muted 展示
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import UiTag from '../ui/UiTag.vue';
import type { RunStatus } from '../../api/runDiagnostics';

const props = defineProps<{
  status: RunStatus | null;
}>();

const { t } = useI18n();

// 状态 → 色调：终态成功绿、失败红、待核查橙、运行中蓝、其余中性
const tone = computed<'default' | 'muted' | 'success' | 'danger' | 'info'>(() => {
  switch (props.status) {
    case 'SUCCEEDED':
      return 'success';
    case 'FAILED':
      return 'danger';
    case 'NEEDS_RECONCILIATION':
      return 'default';
    case 'RUNNING':
    case 'CLAIMED':
      return 'info';
    default:
      return 'muted';
  }
});

// 状态文案 key：未知状态回退到「未知」
const label = computed(() => {
  if (props.status === null) {
    return t('common.unknown');
  }
  return t(`diagnostics.runStatus.${props.status}`);
});
</script>

<template>
  <UiTag :tone="tone" size="sm" shape="pill">{{ label }}</UiTag>
</template>

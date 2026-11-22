// 核查表单校验与冲突提示测试
import { beforeEach, describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import zhCN from '../../../locales/zh-CN.json';
import en from '../../../locales/en.json';
import RunReconciliationForm from '../RunReconciliationForm.vue';
import type { RunSummary } from '../../../api/runDiagnostics';

// 独立 i18n 实例，避免依赖全局 app
function makeI18n() {
  return createI18n({
    legacy: false,
    locale: 'zh-CN',
    fallbackLocale: 'zh-CN',
    messages: { 'zh-CN': zhCN, en },
  });
}

// 构造待核查运行
function makePendingRun(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: 'job-5-a2',
    id: 12,
    job_id: 5,
    job_attempt_no: 2,
    agent_id: 3,
    team_id: 1,
    status: 'NEEDS_RECONCILIATION',
    error_category: null,
    started_at: '2026-01-01T00:00:00Z',
    finished_at: null,
    reconciled_at: null,
    reconciliation_resolution: null,
    reconciliation_note: null,
    room_uuid: null,
    room_key_snapshot: null,
    ...overrides,
  };
}

function mountForm(run: RunSummary, submitting = false) {
  return mount(RunReconciliationForm, {
    props: { run, submitting },
    global: { plugins: [makeI18n()] },
  });
}

describe('RunReconciliationForm', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('备注去空白为空时提交不可用', async () => {
    const wrapper = mountForm(makePendingRun());
    // 选择结论但备注只有空白
    await wrapper.findAll('.recon-form__option')[0].trigger('click');
    const textarea = wrapper.find('.recon-form__note-input');
    (textarea.element as HTMLTextAreaElement).value = '   ';
    await textarea.trigger('input');
    expect((wrapper.find('.primary-button').element as HTMLButtonElement).disabled).toBe(true);
  });

  it('结论未选时提交不可用', async () => {
    const wrapper = mountForm(makePendingRun());
    const textarea = wrapper.find('.recon-form__note-input');
    (textarea.element as HTMLTextAreaElement).value = '外部日志确认';
    await textarea.trigger('input');
    expect((wrapper.find('.primary-button').element as HTMLButtonElement).disabled).toBe(true);
  });

  it('结论+有效备注后提交并携带结论文本', async () => {
    const wrapper = mountForm(makePendingRun());
    await wrapper.findAll('.recon-form__option')[1].trigger('click');
    const textarea = wrapper.find('.recon-form__note-input');
    (textarea.element as HTMLTextAreaElement).value = '  工单 88 已确认  ';
    await textarea.trigger('input');
    await wrapper.find('.primary-button').trigger('click');
    const emitted = wrapper.emitted('submit');
    expect(emitted).toHaveLength(1);
    // 备注去空白
    expect(emitted![0][0]).toEqual({ resolution: 'EFFECT_CONFIRMED_DONE', note: '工单 88 已确认' });
  });

  it('已核查过的运行不渲染表单操作区', () => {
    const wrapper = mountForm(makePendingRun({ reconciled_at: '2026-01-02T00:00:00Z' }));
    expect(wrapper.find('.recon-form__options').exists()).toBe(false);
    expect(wrapper.find('.recon-form__done').exists()).toBe(true);
  });

  it('非待核查状态不渲染表单操作区', () => {
    const wrapper = mountForm(makePendingRun({ status: 'RUNNING' }));
    expect(wrapper.find('.recon-form__options').exists()).toBe(false);
  });

  it('markConflict 后展示刷新提示且不自动重发', async () => {
    const wrapper = mountForm(makePendingRun());
    expect(wrapper.find('.recon-form__conflict').exists()).toBe(false);
    (wrapper.vm as unknown as { markConflict: () => void }).markConflict();
    await wrapper.vm.$nextTick();
    expect(wrapper.find('.recon-form__conflict').exists()).toBe(true);
    // 冲突提示只展示，不产生 submit 事件
    expect(wrapper.emitted('submit')).toBeUndefined();
  });
});

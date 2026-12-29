import { model, state } from '../core.js'
import {
  ready, locked, chosen, adjacent, listen, pauseListening, stopListening, generate, checkpoint,
} from '../editor.js'
import { structureBlocked, applyStructure } from '../structure.js'
import { cancelJob } from '../queue.js'
import { computed, ref, onMounted, onUnmounted } from '../vue.js'

export default {
  name: 'EditorControls',
  template: /* html */ `
    <footer class="line editor-controls" ref="toolbar">
      <span id="msg" class="push" role="status" :class="{error:model.error}">
        {{model.message}}
        <small v-if="state?.historyNotice && state.historyNotice !== model.message">{{state.historyNotice}}</small>
      </span>
      <template v-if="state">
        <button id="undo" :disabled="!!structureBlocked || !state.undoDepth" :title="structureBlocked || 'Ctrl+Z'"
                @click="applyStructure({kind:'undo'})">Отмена ({{state.undoDepth || 0}})</button>
        <button id="redo" :disabled="!!structureBlocked || !state.redoDepth" :title="structureBlocked || 'Ctrl+Y'"
                @click="applyStructure({kind:'redo'})">Повтор ({{state.redoDepth || 0}})</button>
        <button id="deleteChosen" class="cancel" v-if="chosen.length"
                :disabled="!!structureBlocked || chosen.length===model.drafts.length"
                @click="applyStructure({kind:'delete', indices:chosen})">Удалить ({{chosen.length}})</button>
      </template>
      <button id="listen" :hidden="chosen.length<2" @click="listen">
        ▶ Прослушать подряд ({{chosen.length}})
      </button>
      <button id="pauseListen" :hidden="!model.listenLabel" @click="pauseListening">{{model.listenLabel}}</button>
      <button id="stopListen" :hidden="!model.listenLabel" @click="stopListening()">■ Стоп</button>
      <button
        class="cancel"
        id="stopChapter"
        :hidden="!state?.active||stopping"
        @click="cancelJob(state.id)"
      >
        Отменить главу
      </button>
      <button
        id="together"
        :hidden="chosen.length<2||state?.active"
        :disabled="!adjacent||chosen.length>4"
        @click="generate(undefined,chosen)"
      >
        Озвучить вместе
      </button>
      <button
        id="merge"
        :hidden="!chosen.length||state?.active"
        :disabled="!adjacent || !!structureBlocked"
        @click="applyStructure({kind:'merge', indices:chosen})"
      >
        {{adjacent?'Объединить ('+chosen.length+')':'Выберите соседние фрагменты'}}
      </button>
      <button id="save" :hidden="!state" @click="checkpoint" :disabled="allLocked || model.busy">Сохранить копию</button>
      <button class="primary" id="build" :hidden="!state || chosen.length > 0 && !state.active"
              @click="generate()" :disabled="!state||state.active||model.busy">
        {{ buildLabel }}
      </button>
    </footer>
  `,
  setup() {
    const toolbar = ref(null)
    let frame
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        if (toolbar.value)
          document.documentElement.style.setProperty('--toolbar-height', toolbar.value.offsetHeight + 'px')
      })
    })
    onMounted(() => observer.observe(toolbar.value))
    onUnmounted(() => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      document.documentElement.style.removeProperty('--toolbar-height')
    })
    onUnmounted(stopListening)
    const buildLabel = computed(() => {
      if (state.value?.assembly) return 'Сборка главы…'
      if (state.value?.active) return 'Озвучка в фоне'
      return ready.value === model.drafts.length ? 'Собрать главу' : 'Озвучить и собрать'
    })
    const allLocked = computed(() => model.drafts.every((_, i) => locked(i)))
    const stopping = computed(() => model.batches?.[state.value?.id]?.cancelled)
    return {
      model,
      toolbar,
      state,
      stopping,
      buildLabel,
      allLocked,
      chosen,
      adjacent,
      listen,
      pauseListening,
      stopListening,
      generate,
      applyStructure, structureBlocked,
      checkpoint,
      cancelJob,
    }
  },
}

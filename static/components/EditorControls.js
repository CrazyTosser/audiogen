import { model, state } from '../core.js'
import {
  ready, locked, chosen, adjacent, listen, pauseListening, stopListening, generate, mergeRows, checkpoint, restore,
} from '../editor.js'
import { cancelJob } from '../queue.js'
import { computed, onUnmounted } from '../vue.js'

export default {
  name: 'EditorControls',
  template: /* html */ `
    <footer class="line editor-controls">
      <span id="msg" class="push" role="status" :class="{error:model.error}">
        {{model.message}}
      </span>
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
        :disabled="!adjacent"
        @click="mergeRows"
      >
        {{adjacent?'Объединить ('+chosen.length+')':'Выберите соседние фрагменты'}}
      </button>
      <button id="restore" @click="restore" :hidden="!state?.saved" :disabled="state?.active">
        Восстановить
      </button>
      <button id="save" @click="checkpoint" :disabled="allLocked">Сохранить главу</button>
      <button class="primary" id="build" @click="generate()" :disabled="!state||state.active||model.busy">
        {{ buildLabel }}
      </button>
    </footer>
  `,
  setup() {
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
      mergeRows,
      checkpoint,
      restore,
      cancelJob,
    }
  },
}

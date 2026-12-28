import { model, voiceLabel } from '../core.js'
import { ref } from '../vue.js'

export default {
  name: 'VoiceDialog',
  template: /* html */ `
    <dialog id="switchVoice" ref="dialog" @close="finish" aria-labelledby="question">
      <h2 id="question">Сохранить правки при смене голоса?</h2>
      <p id="destination">{{destination}}</p>
      <p>
        Перенос сохранит текст, паузы и объединения. Сброс вернёт исходное разбиение после нормализации.
        Записи другого голоса не переносятся.
      </p>
      <form method="dialog">
        <button class="primary" value="keep" :disabled="active" autofocus>
          Перенести текущие правки
        </button>
        <button value="existing">Открыть версию выбранного голоса</button>
        <button value="reset" :disabled="active">Сбросить до нормализованного текста</button>
        <button value="cancel">Отмена</button>
      </form>
    </dialog>
  `,
  setup(_, { expose }) {
    const dialog = ref(null),
      destination = ref(''),
      active = ref(false)
    let resolve
    function choose(next, target) {
      active.value = target.active
      destination.value =
        voiceLabel(model.state.voice) +
        ' → ' +
        voiceLabel(next) +
        '. ' +
        (target.active
          ? 'Этот голос занят. Можно открыть его текущую версию.'
          : 'Перенос и сброс заменят рабочую версию главы для ' +
            voiceLabel(next) +
            '. Сохранённая копия останется доступна.')
      dialog.value.returnValue = 'cancel'
      dialog.value.showModal()
      return new Promise((done) => {
        resolve = done
      })
    }
    expose({ choose })
    return { dialog, destination, active, finish: () => resolve(dialog.value.returnValue) }
  },
}

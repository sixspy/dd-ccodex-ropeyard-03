const ViewCutShip = {
  emits: ["msg"],
  data() {
    return {
      desk: null,
      reels: [],
      eligibility: [],
      form: { order_code: "", reel_id: null, cut_m: 100, dest: "", note: "", mode: "formal" },
    };
  },
  async mounted() {
    await this.reload();
  },
  computed: {
    eligibilityMap() {
      const m = {};
      for (const e of this.eligibility) m[e.reel_id] = e;
      return m;
    },
  },
  methods: {
    async reload() {
      try {
        this.desk = (await RopeApi.cutDesk()).data;
        // 资格灯只准消费服务端联查视图，前端不臆造绿灯
        this.eligibility = this.desk.eligibility || (await RopeApi.cutEligibility()).items || [];
        this.reels = (await RopeApi.reels()).items || [];
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    rowFor(reelId) {
      return this.eligibilityMap[reelId] || null;
    },
    formalBlocked() {
      if (this.form.mode !== "formal" || this.form.reel_id == null) return "";
      const row = this.rowFor(Number(this.form.reel_id));
      return row && !row.can_ship_formal ? row.reason : "";
    },
    async create() {
      const block = this.formalBlocked();
      if (block) {
        this.$emit("msg", block);
        return;
      }
      try {
        await RopeApi.cutCreate({
          order_code: this.form.order_code,
          reel_id: Number(this.form.reel_id),
          cut_m: Number(this.form.cut_m),
          dest: this.form.dest,
          note: this.form.note,
          mode: this.form.mode,
        });
        this.$emit("msg", "发运单已提交");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    async promote(id) {
      try {
        await RopeApi.cutPromote(id);
        this.$emit("msg", "影子发运已升正");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>裁切发运</h2>
      <p style="color:#9aadc2">正式发运须有合格正式检定并立即扣余长；影子单升正时再扣。缺合格正式检时正式区与余长扣减同次为零。</p>
      <div class="row">
        <label>单号<input v-model="form.order_code"/></label>
        <label>卷盘
          <select v-model="form.reel_id">
            <option :value="null">选择</option>
            <option v-for="r in reels" :key="r.id" :value="r.id">{{ r.reel_code }} 余{{ r.residual_m }}</option>
          </select>
        </label>
        <label>裁切米<input type="number" v-model.number="form.cut_m"/></label>
        <label>去向<input v-model="form.dest"/></label>
        <label>模式
          <select v-model="form.mode"><option value="formal">正式</option><option value="shadow">影子</option></select>
        </label>
        <button class="btn" :disabled="!!formalBlocked()" @click="create">提交</button>
      </div>
      <p v-if="formalBlocked()" class="msg" style="color:var(--danger)">禁发运：{{ formalBlocked() }}</p>
    </div>
    <div class="panel">
      <h2>发运资格 · 合格章与余长同屏</h2>
      <table>
        <thead><tr><th>卷盘</th><th>合格章</th><th>等级</th><th>余长米</th><th>正式发运</th><th>缘由</th></tr></thead>
        <tbody>
          <tr v-for="e in eligibility" :key="e.reel_id">
            <td>{{ e.reel_code }}</td>
            <td>
              <span class="badge-gap"></span>
              <span class="tag" :class="e.has_formal_proof ? (e.grade==='不合格'?'bad':'ok') : 'bad'">
                {{ e.has_formal_proof ? '正式检' : '缺合格检' }}
              </span>
            </td>
            <td>{{ e.grade || '—' }}</td>
            <td>{{ e.residual_m }}</td>
            <td>
              <span class="tag" :class="e.can_ship_formal ? 'ok' : 'bad'">
                {{ e.can_ship_formal ? '可发' : '禁发' }}
              </span>
            </td>
            <td style="color:var(--muted)">{{ e.reason || '合格章齐备' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel" v-if="desk">
      <h2>正式发运 · 合计 {{ desk.total_cut_m }} 米</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>米</th><th>去向</th></tr></thead>
        <tbody>
          <tr v-for="o in desk.formal" :key="o.id">
            <td>{{ o.order_code }}</td><td>{{ o.reel_id }}</td><td>{{ o.cut_m }}</td><td>{{ o.dest }}</td>
          </tr>
        </tbody>
      </table>
      <h2 style="margin-top:14px">影子发运</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>米</th><th></th></tr></thead>
        <tbody>
          <tr v-for="o in desk.shadow" :key="o.id">
            <td>{{ o.order_code }}</td><td>{{ o.reel_id }}</td><td>{{ o.cut_m }}</td>
            <td><button class="btn secondary" @click="promote(o.id)">升正</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`,
};

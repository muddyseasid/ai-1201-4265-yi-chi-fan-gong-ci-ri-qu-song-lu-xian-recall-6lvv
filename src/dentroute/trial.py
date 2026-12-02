''':mod:`dentroute.trial` 管理取送承诺的两套路线排序试跑。

一个取件点在同一试跑批次（:attr:`Trial.epoch`）内按签收结果在两种排序间分流：

* 该取件点的新排序签收样本不足 :attr:`Trial.min_samples` 时，继续给它新排序
  曝光，避免没有本地历史的取件点被全站签收率一直压住；每个取件点每批次的新
  排序放量上限为 :attr:`Trial.cap` 次出单回执，超过后交回对照排序，避免挤掉
  已证实可靠的班次。
* 攒够样本后，比较该取件点的新排序签收率与全站对照排序的签收率；对照排序
  尚无所属样本时以其余排序的合并签收率为基线。只有新排序严格更高才继续用它，
  同分或更低交回对照排序。
* 批次编号取自取送动作配置行自身的发布版本。换版后迟到上报的签收记录仍归
  在产生它曝光的原批次，当前批次的分流只读本批次样本。
'''

from dataclasses import dataclass, replace


CONTROL = 'control'
CANDIDATE = 'candidate'
EXPERIMENT = 'route-ranking-v2'
ORDERINGS = {CONTROL: 'deadline-first', CANDIDATE: 'evidence-first'}
MIN_SAMPLES = 3
CANDIDATE_CAP = 4
TRIAL_FIELDS = frozenset(('trial_experiment', 'trial_candidate', 'trial_min_samples', 'trial_candidate_cap'))


@dataclass(frozen=True, slots=True)
class Trial:
    experiment: str
    version: int
    control: str
    candidate: str
    min_samples: int
    cap: int
    arm: str | None = None

    @property
    def epoch(self):
        return f'{self.experiment}:{self.version}'

    def assigned(self, arm):
        return replace(self, arm=arm)

    def allocation(self):
        return self.experiment, self.arm, self.epoch

    def ordering(self):
        return ORDERINGS.get(self.arm)

    def describe(self):
        return {'experiment': self.experiment, 'arm': self.arm, 'ordering': self.ordering(),
                'epoch': self.epoch, 'version': self.version,
                'min_samples': self.min_samples, 'candidate_cap': self.cap}


def configure(fields, version):
    '''Build the batch settings from the active publication row.'''
    settings = fields.get('fields', fields)
    return Trial(
        settings.get('trial_experiment', EXPERIMENT),
        version,
        CONTROL,
        settings.get('trial_candidate', CANDIDATE),
        settings.get('trial_min_samples', MIN_SAMPLES),
        settings.get('trial_candidate_cap', CANDIDATE_CAP),
        CONTROL,
    )


def _totals(routes):
    signed = sum(row.get('signed', 0) for row in routes.values())
    total = sum(row.get('total', 0) for row in routes.values())
    return signed, total


def _merged_rate(arms):
    signed = total = 0
    for routes in arms.values():
        arm_signed, arm_total = _totals(routes)
        signed += arm_signed
        total += arm_total
    return signed / total if total else None


def choose(trial, samples):
    '''Pick one ordering for this pickup point.

    ``samples`` carries ``pickup`` (per pickup, arm -> route sample map),
    ``site`` (per arm, all pickups, route sample map) and ``exposures``
    (per pickup, arm -> counted receipts), all for the current batch.
    '''
    pickup = samples.get('pickup', {})
    site = samples.get('site', {})
    candidate = pickup.get(trial.candidate, {})
    _, candidate_total = _totals(candidate)

    if candidate_total < trial.min_samples:
        # Scoped ramp-up: this pickup has too little local evidence, so it keeps
        # the new ordering instead of being judged by the site-wide rate - but
        # only until the batch's candidate budget for this pickup is spent,
        # so volume cannot crowd out the already-proven shifts.
        if samples.get('exposures', {}).get(trial.candidate, 0) < trial.cap:
            return trial.candidate
        return trial.control

    # Baseline: the proven control ordering's site-wide signing rate.  Until it
    # has samples, the remaining (non-candidate) arms stand in for it.
    baseline = _merged_rate({trial.control: site.get(trial.control, {})})
    if baseline is None:
        baseline = _merged_rate({arm: routes for arm, routes in site.items()
                                 if arm != trial.candidate})

    candidate_rate = _merged_rate({trial.candidate: candidate})
    if baseline is None or candidate_rate is None:
        return trial.control
    return trial.candidate if candidate_rate > baseline else trial.control


def operational_priority(option, frame):
    '''Two orderings over recalled handoffs; the receipt states which one ran.'''
    at = frame.demand.at
    itinerary = option.custody_details.get('itinerary', {})
    finish = itinerary.get('finish', at)
    cost = option.custody_details.get('transfer_cost', 10 ** 5)
    active = frame.internal.get('trial')
    if active is not None and active.arm == active.candidate:
        return (-option.score, finish, cost, option.ref)
    return (finish, cost, -option.score, option.ref)

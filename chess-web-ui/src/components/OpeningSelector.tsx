export type OpeningSettings = {opening: string; bookMoves: number};
export const defaultOpening: OpeningSettings = {opening: 'auto', bookMoves: 8};

export default function OpeningSelector({options, value, onChange, side = ''}: {
    options: Record<string,string>;
    value: OpeningSettings;
    onChange: (value: OpeningSettings) => void;
    side?: string;
}) {
    if (!Object.keys(options).length) return null;
    return <>
        <label>Deschidere preferată
            <select aria-label={`Deschidere preferată ${side}`.trim()} value={value.opening}
                onChange={e => onChange({...value, opening: e.target.value})}>
                {Object.entries(options).map(([id,name]) => <option key={id} value={id}>{name}</option>)}
            </select>
        </label>
        {value.opening !== 'off' && <label>Limită de teorie
            <select aria-label={`Limită de teorie ${side}`.trim()} value={value.bookMoves}
                onChange={e => onChange({...value, bookMoves: Number(e.target.value)})}>
                {Array.from({length: 20}, (_, i) =>
                    <option key={i} value={i+1}>{i+1} {i ? 'mutări complete' : 'mutare completă'}</option>)}
            </select>
        </label>}
    </>;
}

import { type SpringBeanMetadata } from '../../core/ingestion/frameworks/spring/bean-catalog.js';
export declare function queryClassBeanMetadata(lbugPath: string, symbolId: string, symbolType: string): Promise<SpringBeanMetadata | undefined>;
